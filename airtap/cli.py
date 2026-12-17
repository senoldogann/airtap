"""Airtap CLI — `airtap start`, `airtap demo`, `airtap doctor`."""

from __future__ import annotations

import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from airtap.config import DEFAULT_PORT, AirtapConfig, get_lan_ip
from airtap.os.native_bridge import has_native_binary, run_native_info
from airtap.os.perception import check_macos_permissions
from airtap.server.app import AirtapRuntime, create_app
from airtap.server.tunnel import QuickTunnel, render_terminal_qr

app = typer.Typer(help="Airtap — Control your computer from your phone by voice & touch.", no_args_is_help=True)
console = Console()


def _open_browser_when_ready(url: str, port: int, timeout_s: float = 5.0) -> None:
    """Open desktop URL only once uvicorn is actually accepting TCP connections."""

    def _wait_and_open() -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    pass
                webbrowser.open(url)
                return
            except OSError:
                time.sleep(0.03)
        webbrowser.open(url)

    threading.Thread(target=_wait_and_open, daemon=True, name="airtap-browser-open").start()


HUD_BIN = Path(__file__).resolve().parent / "bin" / "airtap-hud"


def _launch_hud_when_ready(port: int, token: str, holder: list[subprocess.Popen[bytes]], timeout_s: float = 5.0) -> None:
    """Launch native macOS 26 Living Cell HUD once uvicorn is accepting TCP connections."""
    if not HUD_BIN.is_file():
        return

    def _wait_and_spawn() -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.03)
        try:
            proc = subprocess.Popen(
                [str(HUD_BIN), "--port", str(port), "--token", token],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            holder.append(proc)
        except OSError:
            pass

    threading.Thread(target=_wait_and_spawn, daemon=True, name="airtap-hud-launch").start()


def _launch(cfg: AirtapConfig, open_desktop: bool, *, requested_live: bool = False, use_hud: bool = False) -> None:
    tunnel: QuickTunnel | None = None
    hud_procs: list[subprocess.Popen[bytes]] = []
    public_url = f"http://{get_lan_ip()}:{cfg.port}"

    if requested_live and cfg.demo_mode:
        console.print("[yellow]Warning: --live requested with no API keys — locked to Demo Dry-Run mode for safety.[/yellow]")

    if cfg.use_tunnel:
        console.print("[dim]Starting cloudflared HTTPS quick tunnel (enables iOS Safari microphone)...[/dim]")
        tunnel = QuickTunnel(cfg.port)
        t_url = tunnel.start()
        if t_url:
            public_url = t_url
            cfg.host = "127.0.0.1"  # Bind localhost only when HTTPS tunnel is verified up
        else:
            cfg.host = "0.0.0.0"  # Keep LAN reachable when tunnel falls back to Wi-Fi
            console.print("[yellow]cloudflared tunnel unavailable — falling back to local Wi-Fi URL.[/yellow]")

    runtime = AirtapRuntime(cfg, public_base_url=public_url)
    fastapi_app = create_app(runtime)

    mode_label = (
        "[bold yellow]DEMO (zero-key)[/bold yellow]"
        if cfg.demo_mode
        else (
            "[bold cyan]DRY-RUN[/bold cyan]"
            if cfg.dry_run
            else ("[bold red]YOLO LIVE (no approvals · Esc×2 armed)[/bold red]" if cfg.yolo_mode else "[bold green]LIVE[/bold green]")
        )
    )

    qr_ascii = render_terminal_qr(runtime.pairing_url)
    console.print()
    console.print(
        Panel.fit(
            f"[bold white]Airtap[/bold white]  {mode_label}\n"
            f"[dim]Decider:[/dim] {cfg.decider_model}   [dim]Planner:[/dim] {cfg.planner_spec}\n"
            f"[dim]Voice:[/dim]   {cfg.live_model if cfg.live_voice_available else 'Browser STT / Text'}\n\n"
            f"[bold]Phone (scan QR):[/bold]  {runtime.pairing_url}\n"
            f"[bold]macOS HUD:[/bold]        {runtime.desktop_url}\n\n"
            f"{qr_ascii}",
            border_style="bright_black",
            padding=(1, 2),
        )
    )

    if use_hud:
        if HUD_BIN.is_file():
            _launch_hud_when_ready(cfg.port, cfg.pair_token, hud_procs)
        else:
            console.print("[yellow]Native HUD binary not built yet — run `make hud` first.[/yellow]")
    elif open_desktop:
        _open_browser_when_ready(runtime.desktop_url, cfg.port)

    try:
        uvicorn.run(
            fastapi_app,
            host=cfg.host,
            port=cfg.port,
            log_level="warning",
            ws_per_message_deflate=False,
        )
    finally:
        for hp in hud_procs:
            if hp.poll() is None:
                hp.terminate()
                try:
                    hp.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    hp.kill()
        if tunnel:
            tunnel.stop()


@app.command()
def start(
    live: bool = typer.Option(False, "--live", help="Enable live OS input injection (default is safe dry-run)."),
    yolo: bool = typer.Option(False, "--yolo", help="Full YOLO live mode: skip Risk-2 approval prompts (STOP/Esc×2 still active)."),
    tunnel: bool = typer.Option(False, "--tunnel", help="Expose HTTPS quick tunnel via cloudflared for iPhone mic/5G."),
    hud: bool = typer.Option(False, "--hud", help="Launch native macOS 26 Liquid Glass Living Cell HUD + Menu Bar companion."),
    port: int = typer.Option(DEFAULT_PORT, "--port", help="Local port to bind."),
    planner: str = typer.Option(
        "auto",
        "--planner",
        help="Planner spec (auto = fast/smart Gemini routing; or pin one: gemini:gemini-3.5-flash-lite, opencode:deepseek-v4.1-flash-ultra-fast, demo).",
    ),
    no_open: bool = typer.Option(False, "--no-open", help="Do not automatically open the macOS Companion browser tab."),
) -> None:
    """Start Airtap server and print phone QR code."""
    want_live = live or yolo
    cfg = AirtapConfig.load(
        dry_run=not want_live,
        yolo_mode=yolo,
        demo_mode=False,
        port=port,
        use_tunnel=tunnel,
        planner_spec=planner,
    )
    _launch(cfg, open_desktop=not no_open, requested_live=want_live, use_hud=hud)


@app.command()
def demo(
    tunnel: bool = typer.Option(False, "--tunnel", help="Expose HTTPS quick tunnel via cloudflared."),
    hud: bool = typer.Option(False, "--hud", help="Launch native macOS 26 Liquid Glass Living Cell HUD."),
    port: int = typer.Option(DEFAULT_PORT, "--port", help="Local port to bind."),
    no_open: bool = typer.Option(False, "--no-open", help="Do not automatically open the macOS Companion browser tab."),
) -> None:
    """Instant zero-key demo: live desktop canvas + phone QR + Touch-to-Point + Safety Gate."""
    cfg = AirtapConfig.load(dry_run=True, demo_mode=True, port=port, use_tunnel=tunnel, planner_spec="demo")
    _launch(cfg, open_desktop=not no_open, requested_live=False, use_hud=hud)


@app.command()
def doctor() -> None:
    """Inspect macOS permissions, native engine, API keys (names only), and tunnel availability."""
    cfg = AirtapConfig.load()
    perms = check_macos_permissions()

    table = Table(title="Airtap Doctor", border_style="bright_black", header_style="bold")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Note")

    def _row(name: str, ok: bool, note: str) -> None:
        table.add_row(name, "[green]OK[/green]" if ok else "[yellow]MISSING[/yellow]", note)

    native_info = run_native_info()
    _row(
        "Native Swift 6 Engine (ScreenCaptureKit+Vision)",
        bool(has_native_binary() and native_info and native_info.get("ok")),
        f"{native_info.get('screen_w')}x{native_info.get('screen_h')} arm64 GPU+Cursor+OCR+Daemon" if native_info else "Run `make native`",
    )
    _row("macOS Screen Recording", perms["screen_recording"], "System Settings → Privacy & Security → Screen Recording")
    _row("macOS Accessibility", perms["accessibility"], "System Settings → Privacy & Security → Accessibility")
    input_ok = bool(native_info.get("input_monitoring")) if native_info else False
    _row("macOS Input Monitoring (Global Esc×2)", input_ok, "System Settings → Privacy & Security → Input Monitoring")
    _row("cloudflared (HTTPS Tunnel)", bool(shutil.which("cloudflared")), "Required for iOS Safari mic over Wi-Fi/5G")
    _row("GEMINI_API_KEY", bool(cfg.gemini_api_key), "Enables Gemini Decision 2 (150ms, $0 out) + Gemini Live (free tier)")
    _row("OPENCODE_API_KEY", bool(cfg.opencode_api_key), "Enables DeepSeek V4.1 Flash Ultra Fast ($0.024/1M cached)")
    _row("DEEPSEEK_API_KEY", bool(cfg.deepseek_api_key), "Optional direct DeepSeek API")
    _row("OPENROUTER_API_KEY", bool(cfg.openrouter_api_key), "Optional OpenRouter BYOM")

    console.print(table)
    console.print(
        f"\n[dim]Resolved Decider:[/dim] [bold]{cfg.decider_model}[/bold]   "
        f"[dim]Resolved Planner:[/dim] [bold]{cfg.planner_spec}[/bold]\n"
        f"[dim]Run[/dim] [bold]airtap demo[/bold] [dim]to try immediately with zero keys.[/dim]"
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
