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
 *   Agar app abhi running nahi hai to PHP use khud start kar deta hai
 *   (setsid + background) - isliye server reboot ke baad bhi pehla request
 *   hi app ko uthata hai (self-healing, koi cron ki zaroorat nahi).
 *
 * CONFIG
 *   $DOMAIN_DIR  - domain folder (venv + app.sock + log)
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


/** App ko background me start karta hai (setsid -> SSH session band hone par bhi chalta hai). */
function ekart_start_app(
    string $domainDir,
    string $appDir,
    string $socket,
    string $python,
    string $serveFile,
    string $logFile
): void {
    if (!function_exists('exec') || !is_file($python) || !is_file($serveFile)) {
        return;
    }
    $cmd = sprintf(
        'cd %s && EKART_UNIX_SOCKET=%s EKART_DATA_DIR=%s EKART_PRIVATE_DIR=%s '
        . 'PYTHONUNBUFFERED=1 setsid %s %s >> %s 2>&1 < /dev/null &',
        escapeshellarg($appDir),
        escapeshellarg($socket),
        escapeshellarg($appDir . '/data'),
        escapeshellarg($domainDir . '/private'),
        escapeshellarg($python),
        escapeshellarg($serveFile),
        escapeshellarg($logFile)
    );
    @exec($cmd);
}


/** App start hone tak wait (max ~20s). */
function ekart_wait_for_app(string $socket, float $seconds = 20.0): bool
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


// ── app ko ready karo ────────────────────────────────────────────────────────
if (!ekart_socket_alive($APP_SOCKET)) {
    @unlink($APP_SOCKET); // stale socket
    ekart_start_app($DOMAIN_DIR, $APP_DIR, $APP_SOCKET, $PYTHON, $ServeFile, $LOG_FILE);
    if (!ekart_wait_for_app($APP_SOCKET)) {
        http_response_code(503);
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode([
            'ok' => false,
            'error' => 'The application server is not running right now. '
                     . 'Please try again in a minute.',
        ]);
        exit;
    }
}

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
function ekart_call_app(string $socket, string $uri, string $method, array $headers, string $body): ?array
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
        CURLOPT_TIMEOUT          => 180,
        CURLOPT_CONNECTTIMEOUT   => 10,
        CURLOPT_FOLLOWLOCATION   => false,
    ];
    if ($method !== 'GET' && $method !== 'HEAD' && $body !== '') {
        $options[CURLOPT_POSTFIELDS] = $body;
    }
    curl_setopt_array($ch, $options);
    $raw = curl_exec($ch);
    if ($raw === false) {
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
        if (in_array($lname, ['transfer-encoding', 'content-length', 'connection'], true)) {
            continue;
        }
        $outHeaders[] = $line;
    }
    return [$status, $outHeaders, (string)$rawBody];
}


$result = ekart_call_app($APP_SOCKET, $requestUri, $method, $forwardHeaders, (string)$requestBody);

if ($result === null) {
    // app abhi band hai - ek baar restart karke dobara try
    @unlink($APP_SOCKET);
    ekart_start_app($DOMAIN_DIR, $APP_DIR, $APP_SOCKET, $PYTHON, $ServeFile, $LOG_FILE);
    if (ekart_wait_for_app($APP_SOCKET, 20.0)) {
        $result = ekart_call_app($APP_SOCKET, $requestUri, $method, $forwardHeaders, (string)$requestBody);
    }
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
