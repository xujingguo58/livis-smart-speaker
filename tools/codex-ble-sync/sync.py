#!/usr/bin/env python3
"""One sync cycle: fetch Codex usage and push it to the Livis device.

Designed to run once per launchd trigger (StartInterval) and exit; see
com.xujingguo.livis-codex-ble.plist and docs/codex-usage-sync.md §7.
Exit codes: 0 pushed, 1 skipped (retry next cycle), 2 failed (retry next cycle).
"""
import argparse
import asyncio
import logging
import sys
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import transport
import usage

log = logging.getLogger("livis-codex-ble")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true",
                        help="single cycle (default behaviour; kept for clarity)")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--device", choices=("classic", "hl"), default="classic",
                        help="target the original board (default) or the HL round-screen board")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    started = time.time()
    try:
        payload = usage.fetch_quota()
    except usage.UsageError as e:
        log.warning("skip: %s", e)
        return 1
    log.info("fetched: 5h %d%%, weekly %d%% left", payload["f"], payload["w"])

    try:
        status = asyncio.run(transport.push(payload, target=args.device))
    except transport.TransportError as e:
        log.warning("retry later: %s", e)
        return 2
    except Exception as e:  # bleak can raise various CB errors
        log.warning("retry later: %s", e)
        return 2
    log.info("pushed in %.1fs, device updated at %s",
             time.time() - started, status.get("updated"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
