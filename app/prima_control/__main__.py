"""prima control: a desktop app for running prima.cpp on your own laptops over SSH.

    python -m prima_control            the app
    python -m prima_control --demo     with a simulated cluster, to try it without devices
    python -m prima_control --browser  the same UI in your browser, at http://127.0.0.1:8765
"""

import argparse
import sys
import webbrowser

from .api import UI_DIR, Api, serve
from .controller import Controller


def main(argv=None):
    ap = argparse.ArgumentParser(prog="prima_control", description=__doc__.splitlines()[0])
    ap.add_argument("--demo", action="store_true", help="simulated devices, nothing real is contacted")
    ap.add_argument("--browser", action="store_true", help="open the UI in a browser instead of a window")
    ap.add_argument("--port", type=int, default=8765, help="port for --browser (127.0.0.1 only)")
    args = ap.parse_args(argv)

    controller = Controller(demo=args.demo)
    api = Api(controller)

    if args.browser:
        serve(api, args.port)
        url = f"http://127.0.0.1:{args.port}/"
        print(f"prima control is running at {url} (Ctrl+C to quit)")
        webbrowser.open(url)
        try:
            import threading
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            if controller.ring["status"] in ("running", "starting"):
                controller.stop_ring()
        return 0

    try:
        import webview
    except ImportError:
        print("pywebview isn't installed: pip install -r app/requirements.txt (or use --browser)", file=sys.stderr)
        return 1
    window = webview.create_window("prima control" + (" (demo)" if args.demo else ""), str(UI_DIR / "index.html"),
                                   js_api=api, width=1320, height=900, min_size=(960, 640))

    def on_closing():
        # Leave nothing running on the devices when the app closes
        if controller.ring["status"] in ("running", "starting", "benchmark"):
            controller.stop_ring()
    window.events.closing += on_closing
    webview.start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
