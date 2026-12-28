"""Start Sylla-bot:  python run.py   (then open http://127.0.0.1:5000)"""
import argparse

from syllabus_bot import create_app

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Sylla-bot")
    parser.add_argument("--host", default="127.0.0.1", help="Use 127.0.0.1 so only this computer can open it")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--no-scheduler", action="store_true", help="Do not send reminders in the background")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    if args.debug and not loopback:
        parser.error("--debug lets anyone who can reach the page run code on your computer, so it only works with --host 127.0.0.1")
    if not loopback:
        print("WARNING: Sylla-bot has no login. Anyone on your network can read your classes and grades at this address. "
              "Use --host 127.0.0.1 unless you really mean to share it.")
    app = create_app({"SCHEDULER_ENABLED": not args.no_scheduler})
    app.run(host=args.host, port=args.port, debug=args.debug, use_reloader=False)
