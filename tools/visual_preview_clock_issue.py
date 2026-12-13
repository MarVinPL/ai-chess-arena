"""Explicit root maintenance command, never run automatically."""
import argparse
import subprocess
import sys
from tools import visual_preview as vp
from tools import visual_preview_clock as clock


def main():
    parser = argparse.ArgumentParser(description="Publish a bounded Visual Preview time lease")
    parser.add_argument("--uncertainty-ms", type=int,
                        help="independently attested maximum UTC error, including sampling")
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--purpose", choices=clock.PURPOSES)
    parser.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    try:
        vp.require(clock.os.geteuid() == 0, "root issuer required")
        if args.revoke:
            vp.require(args.uncertainty_ms is None and args.seconds is None and args.purpose is None, "invalid revoke options")
            clock.revoke(clock.ROOT)
            print("Time lease revoked")
            return 0
        vp.require(args.purpose in clock.PURPOSES and args.uncertainty_ms is not None and args.seconds is not None
                   and 100 <= args.uncertainty_ms <= 2000 and 1 <= args.seconds <= 300,
                   "invalid lease bounds")
        sync = subprocess.check_output(
            ["/usr/bin/timedatectl", "show", "-p", "NTPSynchronized", "--value"],
            timeout=3, text=True, env={"PATH":"/usr/bin:/bin", "LC_ALL":"C"}).strip()
        state = clock.publish(clock.ROOT, clock.sample_clock,
                              args.uncertainty_ms*1_000_000, args.seconds*clock.NS,
                              synchronized=sync=="yes", purpose=args.purpose)
        print("Time lease generation",state["generation"],args.purpose,"published")
        return 0
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError,vp.PreviewError):
        print("Visual Preview time lease refused",file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
