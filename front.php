<?php
/**
 * Ekart Smart - front controller (LiteSpeed/PHP -> Python WSGI app).
 *
 * WHY THIS FILE EXISTS
 *   Hostinger shared hosting par LiteSpeed .htaccess se 127.0.0.1 par
 *   reverse-proxy nahi kar sakta (whe [P] rule 302 redirect bana deta hai).
 *   Is liye PHP (LiteSpeed ke andar) request ko app ke UNIX socket par bhejta
 *   hai - UNIX socket par firewall nahi lagta.
 *
 * HOW THE APP IS KEPT ALIVE
 *   This host disables exec(), shell_exec() and proc_open(), so the front
 *   controller cannot use them to boot the app. pcntl_fork() + pcntl_exec()
 *   ARE available, and a child created that way:
 *     - becomes its own session leader (posix_setsid),
 *     - is re-parented to init when the request finishes (ppid = 1),
 *     - therefore survives the HTTP request AND SSH session teardown.
 *
 *   That matters on this host: every process started from an SSH session is
 *   killed by the host after ~60 minutes (the SSH context is reaped), which
 *   used to take the whole site down for over an hour. Processes started from
 *   the web server live in the LiteSpeed context and are not reaped.
 *
 *   Therefore every dynamic request:
 *     1. checks the UNIX socket,
 *     2. starts the app (and the supervisor) itself when it is missing.
 *   A reboot or a crash is repaired by the very first visitor.
 *
 * CONFIG
 *   $DOMAIN_DIR  - domain folder (venv + app.sock + log + ops scripts)
 *   $APP_DIR     - app root (public_html)
 */
declare(strict_types=1);

@set_time_limit(0);
@ini_set('memory_limit', '512M');

$DOMAIN_DIR = '/home/u753709245/domains/humanrightswing.in';
$APP_DIR    = $DOMAIN_DIR . '/public_html';
$APP_SOCKET = $DOMAIN_DIR . '/app.sock';
$PYTHON     = $DOMAIN_DIR . '/.venv/bin/python';
$ServeFile  = $APP_DIR . '/serve.py';
$LOG_FILE   = $DOMAIN_DIR . '/app.log';
$SUP_LOG    = $DOMAIN_DIR . '/supervisor.log';


/** Socket par quick connect test. */
function ekart_socket_alive(string $socket): bool
{
    if (!file_exists($socket)) {
        return false;
    }
    $fp = @stream_socket_client('unix://' . $socket, $errno, $errstr, 1.5);
    if ($fp === false) {
        return false;
    }
    fclose($fp);
    return true;
}


/** PID file points to a live process? */
function ekart_pid_alive(string $pidFile): bool
{
    $pid = trim((string) @file_get_contents($pidFile));
    if ($pid === '' || !ctype_digit($pid)) {
        return false;
    }
    $stat = @file_get_contents('/proc/' . $pid . '/stat');
    if ($stat === false || $stat === '') {
        return false;
    }
    // A killed process can still be a zombie for a moment - /proc/<pid>
    // exists but the process is gone. The state field is the 3rd one.
    if (preg_match('/^\d+\s+\(.*\)\s+([A-Z])/', $stat, $m)) {
        return $m[1] !== 'Z' && $m[1] !== 'X';
    }
    return true;
}


/** Is a supervise.sh process running at all? */
function ekart_supervisor_running(): bool
{
    foreach (glob('/proc/[0-9]*/cmdline') ?: array() as $path) {
        $raw = @file_get_contents($path);
        if ($raw === false || $raw === '') {
            continue;
        }
        if (strpos(str_replace("\0", ' ', $raw), 'supervise.sh') !== false) {
            return true;
        }
    }
    return false;
}


/**
 * Environment for child processes.
 * pcntl_exec() REPLACES the whole environment, so it must be spelled out.
 */
function ekart_child_env(array $extra = array()): array
{
    return array_merge(array(
        'PATH'             => '/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin',
        'HOME'             => '/home/u753709245',
        'LANG'             => 'C.UTF-8',
        'LC_ALL'           => 'C.UTF-8',
        'TMPDIR'           => '/tmp',
        'SHELL'            => '/bin/sh',
        'PYTHONUNBUFFERED' => '1',
    ), $extra);
}


/**
 * Runs a shell command detached from the request.
 *
 * The child gets its own session, all stdio is redirected to the log file and
 * the parent never waits for it - so the command keeps running long after the
 * HTTP response has been sent.
 */
function ekart_spawn_bg(string $command, string $logFile, array $env = array()): void
{
    if (!function_exists('pcntl_fork') || !function_exists('pcntl_exec')) {
        return;
    }
    $pid = @pcntl_fork();
    if ($pid === -1) {
        return;
    }
    if ($pid === 0) {
        // ── child ──────────────────────────────────────────────────────────
        @posix_setsid();
        $cmd = 'exec ' . $command
             . ' >> ' . escapeshellarg($logFile)
             . ' 2>&1 < /dev/null';
        // NOTE: argv[0] is supplied by pcntl_exec() itself, so the argument
        // list must start with "-c" - passing array('sh', '-c', ...) makes the
        // shell treat "sh" as a script file and it dies with exit 127.
        @pcntl_exec('/bin/sh', array('-c', $cmd), ekart_child_env($env));
        exit(127);
    }
    // ── parent: keep serving, the child works in the background ────────────
}


/**
 * Is a serve.py process alive?
 *
 * Used as a safety guard: a busy app can refuse a quick socket probe, and the
 * app must NOT be restarted (and its socket removed) while it is still
 * serving. Only a completely missing process justifies a restart.
 */
function ekart_app_process_alive(): bool
{
    foreach (glob('/proc/[0-9]*/cmdline') ?: array() as $path) {
        $raw = @file_get_contents($path);
        if ($raw === false || $raw === '') {
            continue;
        }
        $cmd = str_replace("\0", ' ', $raw);
        if (strpos($cmd, 'serve.py') !== false && strpos($cmd, 'python') !== false) {
            // A zombie still has a /proc entry - check that it really runs.
            $pid = basename(dirname($path));
            $stat = @file_get_contents('/proc/' . $pid . '/stat');
            if ($stat !== false && $stat !== ''
                && preg_match('/^\d+\s+\(.*\)\s+([A-Z])/', $stat, $m)
                && ($m[1] === 'Z' || $m[1] === 'X')) {
                continue;
            }
            return true;
        }
    }
    return false;
}


/**
 * Copies the ops scripts from the repo (public_html/deploy) to the domain
 * folder.
 *
 * The domain folder sits outside the web root, so git auto-deploy does not
 * touch it - the scripts there would keep an old version forever. The repo
 * copy is newer after every deployment, so it is copied over. The supervisor
 * reads start_sock.sh on every loop, so a fresh copy takes effect right away.
 */
function ekart_sync_ops_scripts(string $domainDir, string $appDir): void
{
    $src = $appDir . '/deploy';
    if (!is_dir($src)) {
        return;
    }
    foreach (array('start_sock.sh', 'supervise.sh', 'check_sock.sh',
                   'run_supervisor.sh') as $name) {
        $from = $src . '/' . $name;
        $to   = $domainDir . '/' . $name;
        if (!is_file($from)) {
            continue;
        }
        if (is_file($to) && filemtime($to) >= filemtime($from)) {
            continue;                       // already up to date
        }
        $tmp = $to . '.new';
        if (@copy($from, $tmp)) {
            @chmod($tmp, 0755);
            @rename($tmp, $to);             // atomic replace
        }
    }
}


/**
 * Starts the app (and the supervisor that keeps it alive).
 * Uses the ops scripts when they are installed, otherwise starts the app
 * directly with the venv python.
 */
function ekart_start_app(
    string $domainDir,
    string $appDir,
    string $socket,
    string $python,
    string $serveFile,
    string $logFile
): void {
    $starter = $domainDir . '/start_sock.sh';
    if (is_file($starter)) {
        // start_sock.sh handles the lock, stale socket cleanup and the
        // "is it really up?" verification.
        ekart_spawn_bg('/bin/sh ' . escapeshellarg($starter), $logFile);
        return;
    }
    if (!is_file($python) || !is_file($serveFile)) {
        return;
    }
    $cmd = 'cd ' . escapeshellarg($appDir)
         . ' && exec ' . escapeshellarg($python) . ' ' . escapeshellarg($serveFile);
    ekart_spawn_bg($cmd, $logFile, array(
        'EKART_UNIX_SOCKET' => $socket,
        'EKART_DATA_DIR'    => $appDir . '/data',
        'EKART_PRIVATE_DIR' => $domainDir . '/private',
        // Relay priority (06-Dec): PRIMARY = Hostinger (is hi domain),
        // FALLBACK = byethost (suspended - sirf last resort).
        'EKART_RELAY_URL' => 'https://humanrightswing.in/api/relay.php',
        'EKART_RELAY_FALLBACKS' => 'https://ekart.byethost7.com/api/relay.php',
    ));
}


/**
 * Makes sure the self-healing supervisor is running.
 * supervise.sh takes a directory lock, so concurrent requests cannot spawn
 * duplicate supervisors.
 */
function ekart_ensure_supervisor(string $domainDir, string $supLog): void
{
    if (ekart_pid_alive($domainDir . '/supervisor.pid')
        && ekart_supervisor_running()) {
        return;
    }
    $script = $domainDir . '/supervise.sh';
    if (!is_file($script)) {
        return;
    }
    // The timings are set explicitly: a successor supervisor must never
    // inherit a shortened test value from whatever started it.
    ekart_spawn_bg('/bin/sh ' . escapeshellarg($script), $supLog, array(
        'EKART_SUPERVISE_RENEW_SEC' => '2400',   // renew before 60 min
        'EKART_APP_MAX_AGE_SEC'     => '2700',   // refresh app before 60 min
    ));
}


/** App start hone tak wait (max ~25s). */
function ekart_wait_for_app(string $socket, float $seconds = 25.0): bool
{
    $deadline = microtime(true) + $seconds;
    while (microtime(true) < $deadline) {
        if (ekart_socket_alive($socket)) {
            return true;
        }
        usleep(400000);
    }
    return ekart_socket_alive($socket);
}


/**
 * Makes sure the app is reachable before the request is forwarded.
 *
 * Returns false only when the app is really gone. A socket that is busy for
 * a moment (or a socket file that a deploy just replaced) is waited out -
 * the request is then served normally instead of showing a 503.
 */
function ekart_ensure_app_ready(string $domainDir, string $appDir, string $socket,
                                string $python, string $serveFile, string $logFile): bool
{
    if (ekart_socket_alive($socket)) {
        return true;
    }
    // Busy app quick probe refuse kar sakta hai - use turant mat maro.
    if (ekart_app_process_alive()) {
        if (ekart_wait_for_app($socket, 8.0)) {
            return true;
        }
    } else {
        @unlink($socket); // stale socket
        ekart_start_app($domainDir, $appDir, $socket, $python, $serveFile, $logFile);
        if (ekart_wait_for_app($socket, 25.0)) {
            return true;
        }
    }
    // Last chance: the process may have died in the meantime.
    if (!ekart_app_process_alive()) {
        @unlink($socket);
        ekart_start_app($domainDir, $appDir, $socket, $python, $serveFile, $logFile);
        if (ekart_wait_for_app($socket, 25.0)) {
            return true;
        }
    }
    return ekart_socket_alive($socket);
}


// ── standby relay (/api/relay.php) ─────────────────────────────────────────
// Relay ka PHP file web root ke BAHAR (private/relay.php) hota hai - git
// auto-deploy web root wipe kar deta hai, aur relay file me secret hai
// (public repo me nahi jaa sakta). Is liye front controller use include
// karta hai. Ye fallback relay hai: byethost relay down ho to TMS calls
// yahin se chalte hain.
$ekartReqPath = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH);
if (is_string($ekartReqPath) && preg_match('#^/api/relay(\.php)?$#', $ekartReqPath)) {
    $ekartRelayFile = $DOMAIN_DIR . '/private/relay.php';
    if (is_file($ekartRelayFile)) {
        require $ekartRelayFile;
        exit;
    }
    http_response_code(503);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode(['ok' => false, 'error' => 'RELAY_UNAVAILABLE']);
    exit;
}

// ── ops scripts ko domain folder me sync karo ───────────────────────────────
// (har request par - sirf mtime compare, koi file tab copy hoti hai jab
//  repo wala naya ho)
ekart_sync_ops_scripts($DOMAIN_DIR, $APP_DIR);

// ── app ko ready karo ────────────────────────────────────────────────────────
if (!ekart_ensure_app_ready($DOMAIN_DIR, $APP_DIR, $APP_SOCKET, $PYTHON, $ServeFile, $LOG_FILE)) {
    http_response_code(503);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode([
        'ok' => false,
        'error' => 'The application server is not running right now. '
                 . 'Please try again in a minute.',
    ]);
    exit;
}

// ── supervisor bhi zinda ho (app ko crash-proof banata hai) ──────────────────
ekart_ensure_supervisor($DOMAIN_DIR, $SUP_LOG);

// ── request ko app tak pahunchao ─────────────────────────────────────────────
$requestUri = $_SERVER['REQUEST_URI'] ?? '/';
$method     = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$requestBody = file_get_contents('php://input');

$forwardHeaders = [];
foreach ($_SERVER as $key => $value) {
    if (strpos((string)$key, 'HTTP_') !== 0) {
        continue;
    }
    $name = str_replace(' ', '-', ucwords(strtolower(str_replace('_', ' ', substr((string)$key, 5)))));
    $lower = strtolower($name);
    if (in_array($lower, ['host', 'content-length', 'connection', 'accept-encoding',
                          'proxy-authorization', 'x-forwarded-for'], true)) {
        continue;
    }
    $forwardHeaders[] = $name . ': ' . $value;
}
if (!empty($_SERVER['CONTENT_TYPE'])) {
    $forwardHeaders[] = 'Content-Type: ' . $_SERVER['CONTENT_TYPE'];
}
if (!empty($_SERVER['CONTENT_LENGTH']) && $_SERVER['CONTENT_LENGTH'] > 0 && $requestBody === '') {
    $forwardHeaders[] = 'Content-Length: ' . (int)$_SERVER['CONTENT_LENGTH'];
}

/**
 * App par request bhejta hai (UNIX socket par).
 *
 * @return array{0:int,1:array<int,string>,2:string}|null
 */
function ekart_call_app(string $socket, string $uri, string $method, array $headers, string $body, float $timeout = 52.0): ?array
{
    if (!function_exists('curl_init')) {
        return null;
    }
    $ch = curl_init('http://localhost' . $uri);
    if ($ch === false) {
        return null;
    }
    $options = [
        CURLOPT_UNIX_SOCKET_PATH => $socket,
        CURLOPT_RETURNTRANSFER   => true,
        CURLOPT_HEADER           => true,
        CURLOPT_CUSTOMREQUEST    => $method,
        CURLOPT_HTTPHEADER       => $headers,
        // ⚠️ (09-Dec) 180 s -> 52 s. LiteSpeed 60 s par PHP request ko
        //    kaat kar APNA HTML 504 page bhejta hai -> browser ko JSON
        //    nahi milta ("Unexpected token '<'"). 52 s par hum KHUD JSON
        //    504 bhej dete hain (user ko clear message milta hai).
        CURLOPT_TIMEOUT          => (int)ceil($timeout),
        CURLOPT_CONNECTTIMEOUT   => 8,
        CURLOPT_FOLLOWLOCATION   => false,
    ];
    if ($method !== 'GET' && $method !== 'HEAD' && $body !== '') {
        $options[CURLOPT_POSTFIELDS] = $body;
    }
    curl_setopt_array($ch, $options);
    $raw = curl_exec($ch);
    if ($raw === false) {
        // errno 28 = CURLE_OPERATION_TIMEDOUT (app SLOW, mara hua nahi)
        // errno 7  = CURLE_COULDNT_CONNECT (socket/app dead)
        $GLOBALS['ekart_curl_errno'] = (int)curl_errno($ch);
        $GLOBALS['ekart_curl_error'] = (string)curl_error($ch);
        curl_close($ch);
        return null;
    }
    $status = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
    $headerSize = (int)curl_getinfo($ch, CURLINFO_HEADER_SIZE);
    curl_close($ch);

    $rawHeaders = substr($raw, 0, $headerSize);
    $rawBody    = substr($raw, $headerSize);

    $outHeaders = [];
    foreach (preg_split("/\r?\n/", (string)$rawHeaders) as $line) {
        $line = trim($line);
        if ($line === '' || stripos($line, 'HTTP/') === 0) {
            continue;
        }
        $pos = strpos($line, ':');
        if ($pos === false) {
            continue;
        }
        $lname = strtolower(substr($line, 0, $pos));
        if (in_array($lname, ['transfer-encoding', 'connection'], true)) {
            continue;
        }
        // Content-Length aage bhejo (sirf tab jab wo body ke length se
        // match karta ho). Ye zaroori hai: web server (LiteSpeed) Range
        // request (206) me tabhi sahi range bhejta hai jab response ka
        // length pata ho. Pehle Content-Length hata diya jata tha, is
        // liye poora APK hi bhej diya jata tha aur app ka block-repair
        // download (sirf kharab block dobara mangwana) kaam hi nahi
        // karta tha.
        if ($lname === 'content-length') {
            if ((int)trim(substr($line, $pos + 1)) !== strlen($rawBody)) {
                continue;
            }
            $outHeaders[] = $line;
            continue;
        }
        $outHeaders[] = $line;
    }
    return [$status, $outHeaders, (string)$rawBody];
}


$GLOBALS['ekart_curl_errno'] = 0;
$GLOBALS['ekart_curl_error'] = '';

$result = ekart_call_app($APP_SOCKET, $requestUri, $method, $forwardHeaders, (string)$requestBody);

if ($result === null && (int)$GLOBALS['ekart_curl_errno'] === 28) {
    // ── TIMEOUT (09-Dec) ───────────────────────────────────────────────
    // App SLOW hai (mara hua nahi) - restart/retry mat karo, warna total
    // time 60 s cross kar jayega aur LiteSpeed HTML 504 bhej dega.
    // Turant JSON 504 bhejo - browser ko clear message milega.
    http_response_code(504);
    header('Content-Type: application/json; charset=utf-8');
    header('Retry-After: 10');
    echo json_encode([
        'ok' => false,
        'error' => 'The search took too long (server time limit reached). '
                 . 'Please search fewer IDs at a time, or use the background '
                 . 'bulk search job which has no time limit.',
        'reason' => 'TIMEOUT',
    ]);
    exit;
}

if ($result === null) {
    // app abhi band hai - ek baar restart karke dobara try
    if (!ekart_app_process_alive()) {
        @unlink($APP_SOCKET);
        ekart_start_app($DOMAIN_DIR, $APP_DIR, $APP_SOCKET, $PYTHON, $ServeFile, $LOG_FILE);
    }
    if (ekart_wait_for_app($APP_SOCKET, 20.0)) {
        $result = ekart_call_app($APP_SOCKET, $requestUri, $method, $forwardHeaders, (string)$requestBody, 20.0);
    }
}

if ($result === null) {
    // App abhi bhi reachable nahi - ek last retry (busy socket / deploy race)
    usleep(700000);
    $result = ekart_call_app($APP_SOCKET, $requestUri, $method, $forwardHeaders, (string)$requestBody, 20.0);
}

if ($result === null) {
    http_response_code(502);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode([
        'ok' => false,
        'error' => 'Application is not reachable. Please retry in a few seconds.',
    ]);
    exit;
}

list($status, $outHeaders, $outBody) = $result;

http_response_code($status);
foreach ($outHeaders as $headerLine) {
    header($headerLine, false);
}
echo $outBody;
