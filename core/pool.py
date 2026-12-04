"""Shared thread pools.

⚠️ Hostinger ke Python app me thread ka limit hota hai. Pehle har call
pe naya `ThreadPoolExecutor` banta tha (tms.py, bulkbags.py, bulkpull.py,
contact_bulk.py...) - ek time me bohot saare pools banne se
`RuntimeError: can't start new thread` aata tha aur poora bulk bag job
pause ho jata tha (data safe, par kaam ruka).

Ab:
  * ek module-level shared pool hai (per name) - baar baar naya thread
    nahi banta,
  * `safe_submit` thread na ban sake to SEQUENTIAL chala deta hai
    (data kho jaata nahi, bas thoda slow).
"""
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

_POOLS = {}
_LOCK = threading.Lock()


def get_pool(name="default", workers=6):
    """Shared pool (per name) - zarurat ho to naya banata hai."""
    with _LOCK:
        ex = _POOLS.get(name)
        if ex is None:
            ex = ThreadPoolExecutor(max_workers=max(1, int(workers)),
                                    thread_name_prefix="ek-" + str(name))
            _POOLS[name] = ex
        return ex


def submit_all(pool, fn, items, on_error=None):
    """items ko pool me submit karo.

    Returns (futures_dict, items, sequential_results).
      * normally futures_dict {future: item}
      * agar thread nahi bana (RuntimeError) -> sequential_results list
        (har item ka result) aur futures_dict khali.

    `on_error` optional callable - sequential mode me use hota hai.
    """
    items = list(items)
    futures = {}
    try:
        for it in items:
            futures[pool.submit(fn, it)] = it
        return futures, items, None
    except RuntimeError:
        # thread limit - ek ek karke chalao
        results = []
        for it in items:
            try:
                results.append(fn(it))
            except Exception as e:            # noqa: BLE001
                if on_error is not None:
                    on_error(it, e)
                else:
                    results.append(None)
        return {}, items, results


def collect(futures, fn_result=None):
    """futures ke results collect karo (as_completed)."""
    out = []
    for f in as_completed(futures):
        try:
            out.append((f, f.result()))
        except Exception as e:                # noqa: BLE001
            out.append((f, e))
    return out
