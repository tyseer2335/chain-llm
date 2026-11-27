"""prima control: a desktop app (Windows, macOS, Linux) for running prima.cpp on your own laptops over SSH.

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
        return run_in_browser(controller, api, args.port)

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
    try:
        webview.start()  # WebView2 on Windows, WebKit on macOS, GTK or Qt on Linux
    except Exception as e:  # e.g. a Linux machine with neither GTK nor Qt for the window
        print(f"Couldn't open the app window ({e}).\nOpening it in your web browser instead; "
              "on Linux, installing GTK (python3-gi) or Qt (pip install 'pywebview[qt]') gives you the window.",
              file=sys.stderr)
        return run_in_browser(controller, api, args.port)
    return 0


def run_in_browser(controller, api, port):
    """The same UI in the default browser, served on 127.0.0.1 only."""
    serve(api, port)
    url = f"http://127.0.0.1:{port}/"
    print(f"prima control is running at {url} (Ctrl+C to quit)")
    webbrowser.open(url)
    try:
        import threading
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        if controller.ring["status"] in ("running", "starting", "benchmark"):
            controller.stop_ring()
    return 0


if __name__ == "__main__":
    sys.exit(main())
