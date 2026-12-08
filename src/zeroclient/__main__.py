import argparse
import threading
import webbrowser
from pathlib import Path

from zeroclient.web.server import create_server, p2p_manager


def ensure_webview2():
    """Windows: pywebview работает через WebView2 (Edge). В свежей Windows он есть,
    но нет — качаем и ставим официальный установщик от Microsoft.

    True — можно открывать нативное окно, False — только браузер.
    """
    try:
        import webview
    except ImportError:
        print("pywebview не установлен. Используйте: python main.py --browser")
        return False

    import sys

    if sys.platform != "win32":
        return True

    core = Path(webview.__file__).resolve().parent / "lib" / "Microsoft.Web.WebView2.Core.dll"
    if core.is_file():
        return True

    from urllib.request import urlretrieve

    installer = Path(__import__("tempfile").gettempdir()) / "MicrosoftEdgeWebView2Setup.exe"
    try:
        urlretrieve("https://go.microsoft.com/fwlink/p/?LinkId=2124703", installer)
        import subprocess

        subprocess.run([str(installer), "/silent", "/install"], check=False, timeout=600)
    except Exception:
        pass
    return core.is_file()


def main():
    parser = argparse.ArgumentParser(description="ZeroClient Minecraft Launcher")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--browser", action="store_true", help="Открыть интерфейс в браузере вместо нативного окна"
    )
    parser.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    server = create_server(host=args.host, port=args.port)
    url = f"http://{args.host}:{server.server_port}/"
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    if args.browser or args.no_browser:
        print(f"ZeroClient Web Launcher: {url}")
        if args.browser:
            webbrowser.open(url)
        try:
            server_thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            p2p_manager.close()
        return

    try:
        import webview
    except ImportError:
        print("pywebview не установлен. Используйте: python main.py --browser")
        server.shutdown()
        return

    try:
        window = webview.create_window(
            "ZeroClient Minecraft Launcher",
            url,
            width=1600,
            height=960,
            min_size=(1100, 700),
            resizable=True,
            confirm_close=False,
            background_color="#090b10",
        )
    except Exception:
        # Нативный GUI не поднялся (например, нет дисплея) — браузерный режим
        webbrowser.open(url)
        print(f"Интерфейс открыт в браузере: {url}")
        try:
            server_thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            p2p_manager.close()
        return
    if ensure_webview2():
        webview.start(debug=False)
    else:
        # Без WebView2 окно не покажет интерфейс — открываем в браузере
        webbrowser.open(url)
        print(f"Интерфейс открыт в браузере: {url}")
        try:
            server_thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            p2p_manager.close()


if __name__ == "__main__":
    main()
# -Xms12G -Xmx12G -XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=10 -XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC -XX:+AlwaysPreTouch -XX:InitiatingHeapOccupancyPercent=35 -XX:G1ReservePercent=15 -XX:G1HeapRegionSize=32m -XX:SurvivorRatio=32 -XX:+PerfDisableSharedMem -XX:MaxTenuringThreshold=1
