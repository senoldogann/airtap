"""Airtap CLI — `airtap start`, `airtap demo`, `airtap doctor`."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from datetime import UTC, datetime
from pathlib import Path

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from airtap.config import DEFAULT_PORT, AirtapConfig, get_lan_ip
from airtap.eval.action_eval import ActionRunRecord, load_action_suite, run_action_eval, summarize_actions, write_action_records
from airtap.eval.plan_eval import PlanRunRecord, PlanTaskSuite, load_suite, run_plan_eval, summarize, write_records
from airtap.os.native_bridge import has_native_binary, run_native_info
from airtap.os.perception import check_macos_permissions
from airtap.server.app import AirtapRuntime, create_app
from airtap.server.logfile import attach_server_log
from airtap.server.shutdown import install_exit_signals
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


def keep_awake_argv(pid: int) -> tuple[str, ...]:
    """`caffeinate` holding off idle sleep for as long as process ``pid`` lives; pure.

    Only the system stays awake: the display may still sleep, and the phone's first input wakes it."""
    return ("caffeinate", "-i", "-w", str(pid))


def keep_mac_awake() -> subprocess.Popen[bytes] | None:
    """Keep the Mac from idle-sleeping while the server runs (a sleeping Mac drops the phone); None off a Mac."""
    if platform.system() != "Darwin":
        return None
    return subprocess.Popen(keep_awake_argv(os.getpid()), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _tailscale(args: list[str]) -> str:
    """Run one tailscale CLI command and return its stdout; raises with its stderr when it fails."""
    try:
        out = subprocess.run(["tailscale", *args], capture_output=True, text=True, timeout=15, check=True)
    except subprocess.CalledProcessError as exc:
        raise typer.BadParameter(f"`tailscale {' '.join(args)}` failed (exit {exc.returncode}): {exc.stderr.strip()}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise typer.BadParameter(f"--tailscale needs a running, logged-in Tailscale (`tailscale {' '.join(args)}`: {exc})") from exc
    return out.stdout


def tailscale_dns_name() -> str:
    """This Mac's MagicDNS name (e.g. mac.tailnet.ts.net); raises when HTTPS certificates are off for the tailnet."""
    status = json.loads(_tailscale(["status", "--json"]))
    cert_domains = status.get("CertDomains") or []
    if not isinstance(cert_domains, list) or not cert_domains:
        raise typer.BadParameter("--tailscale needs HTTPS certificates: enable MagicDNS and HTTPS in the Tailscale admin console")
    return str(cert_domains[0])


def tailscale_https_port(local_port: int) -> int:
    """The tailnet HTTPS port Airtap serves on: next to the local one, so other `tailscale serve` entries stay untouched."""
    return local_port + 1


def start_tailscale_https(local_port: int) -> str:
    """Serve the local server over HTTPS inside the tailnet and return its URL.

    Safari gives a page the microphone only in a secure context, so the PWA over plain
    http://<tailscale-ip> had no voice (2026-12-17). `tailscale serve` adds a valid certificate,
    stays tailnet-only, and the server itself binds localhost."""
    dns = tailscale_dns_name()
    https_port = tailscale_https_port(local_port)
    _tailscale(["serve", "--bg", "--yes", f"--https={https_port}", f"http://127.0.0.1:{local_port}"])
    return f"https://{dns}:{https_port}"


def stop_tailscale_https(local_port: int) -> None:
    """Remove the `tailscale serve` entry start_tailscale_https added."""
    _tailscale(["serve", f"--https={tailscale_https_port(local_port)}", "off"])


def _launch(
    cfg: AirtapConfig,
    open_desktop: bool,
    *,
    requested_live: bool = False,
    use_hud: bool = False,
    tailscale_url: str | None = None,
) -> None:
    tunnel: QuickTunnel | None = None
    hud_procs: list[subprocess.Popen[bytes]] = []
    # Tailscale: the phone reaches the Mac directly over WireGuard from any network, with an address
    # that survives restarts and no relay in between (a quick tunnel's single edge connection resets).
    public_url = tailscale_url or f"http://{get_lan_ip()}:{cfg.port}"
    if tailscale_url:
        cfg.host = "127.0.0.1"  # tailscale serve proxies to localhost; nothing else needs the port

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
            f"[dim]Voice:[/dim]   {cfg.transcribe_model if cfg.live_voice_available else 'Browser STT / Text'}\n\n"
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

    log_path = attach_server_log(cfg.data_dir / "logs")
    console.print(f"[dim]Log:[/dim] {log_path}")

    install_exit_signals()
    awake = keep_mac_awake()
    try:
        uvicorn.run(
            fastapi_app,
            host=cfg.host,
            port=cfg.port,
            log_level="warning",
            ws_per_message_deflate=False,
        )
    finally:
        if awake is not None and awake.poll() is None:
            awake.terminate()
        for hp in hud_procs:
            if hp.poll() is None:
                hp.terminate()
                try:
                    hp.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    hp.kill()
        if tunnel:
            tunnel.stop()
        if tailscale_url:
            stop_tailscale_https(cfg.port)


@app.command()
def start(
    live: bool = typer.Option(False, "--live", help="Enable live OS input injection (default is safe dry-run)."),
    yolo: bool = typer.Option(False, "--yolo", help="Full YOLO live mode: skip Risk-2 approval prompts (STOP/Esc×2 still active)."),
    tunnel: bool = typer.Option(False, "--tunnel", help="Expose HTTPS quick tunnel via cloudflared for iPhone mic/5G."),
    tailscale: bool = typer.Option(
        False,
        "--tailscale",
        help="Pair over Tailscale HTTPS (tailscale serve): any network, stable address, no relay, Safari mic works.",
    ),
    hud: bool = typer.Option(False, "--hud", help="Launch native macOS 26 Liquid Glass Living Cell HUD + Menu Bar companion."),
    port: int = typer.Option(DEFAULT_PORT, "--port", help="Local port to bind."),
    planner: str = typer.Option(
        "auto",
        "--planner",
        help="Planner spec (auto = fast/smart Gemini routing; or pin one: gemini:gemini-3.5-flash-lite, opencode:deepseek-v4.1-flash-ultra-fast, demo).",
    ),
    no_open: bool = typer.Option(False, "--no-open", help="Do not automatically open the macOS Companion browser tab."),
    h264_fps: int = typer.Option(60, "--h264-fps", min=1, max=60, help="Frame cap of the phone's H.264 live view."),
) -> None:
    """Start Airtap server and print phone QR code."""
    want_live = live or yolo
    if tunnel and tailscale:
        raise typer.BadParameter("Pick one of --tunnel and --tailscale.")
    ts_url = start_tailscale_https(port) if tailscale else None
    cfg = AirtapConfig.load(
        dry_run=not want_live,
        yolo_mode=yolo,
        demo_mode=False,
        port=port,
        use_tunnel=tunnel,
        planner_spec=planner,
    )
    cfg.stream_h264_fps = h264_fps
    _launch(cfg, open_desktop=not no_open, requested_live=want_live, use_hud=hud, tailscale_url=ts_url)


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
    _row("OPENCODE_GO_API_KEY", bool(cfg.opencode_go_api_key), "OpenCode Go subscription models: --planner opencode-go:<model>")
    _row("claude CLI (Claude plan)", bool(shutil.which("claude")), "--planner claude-cli:<model>; uses your signed-in Claude Code")
    _row("agy CLI (Antigravity plan)", bool(shutil.which("agy")), "--planner agy:<model>; headless Antigravity CLI")
    _row("opencode CLI (Zen free models)", bool(shutil.which("opencode")), "--planner opencode-free:<model>; OpenCode's own plan agent")
    _row("DEEPSEEK_API_KEY", bool(cfg.deepseek_api_key), "Optional direct DeepSeek API")
    _row("OPENROUTER_API_KEY", bool(cfg.openrouter_api_key), "Optional OpenRouter BYOM")

    console.print(table)
    console.print(
        f"\n[dim]Resolved Decider:[/dim] [bold]{cfg.decider_model}[/bold]   "
        f"[dim]Resolved Planner:[/dim] [bold]{cfg.planner_spec}[/bold]\n"
        f"[dim]Run[/dim] [bold]airtap demo[/bold] [dim]to try immediately with zero keys.[/dim]"
    )


def _print_record(record: PlanRunRecord) -> None:
    mark = "[green]PASS[/green]" if record.passed else "[red]FAIL[/red]"
    detail = record.error or "; ".join(record.failures)
    console.print(f"{mark} {record.spec:<44} {record.task_id:<20} {record.latency_ms:>6} ms  [dim]{detail}[/dim]")


@app.command("eval-plan")
def eval_plan(
    spec: list[str] = typer.Option(
        ..., "--spec", "-s", help="Planner spec to evaluate (repeatable), e.g. gemini:gemini-3.5-flash-lite, auto, claude-cli:haiku."
    ),
    repeats: int = typer.Option(1, "--repeats", "-n", min=1, help="Runs of the whole suite per spec."),
    tasks: Path = typer.Option(Path("evals/plan_tasks.json"), "--tasks", help="Task suite JSON."),
    only: list[str] = typer.Option([], "--only", help="Run only these task ids (repeatable)."),
    out_dir: Path = typer.Option(Path("evals/runs"), "--out", help="Directory for the raw JSONL run."),
) -> None:
    """Score planners on fixed desktop snapshots: pass rate and p50/p95 latency, raw runs kept."""
    suite = load_suite(tasks)
    if only:
        suite = PlanTaskSuite(version=suite.version, tasks=[t for t in suite.tasks if t.id in set(only)])
        if not suite.tasks:
            raise typer.BadParameter(f"no task matches --only {only}")

    def config_for(planner_spec: str) -> AirtapConfig:
        return AirtapConfig.load(dry_run=True, planner_spec=planner_spec)

    records = asyncio.run(run_plan_eval(suite, spec, repeats, config_for, _print_record))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"plan-{stamp}.jsonl"
    write_records(out_path, records)

    table = Table(title=f"Planning eval: {len(suite.tasks)} tasks x {repeats}", border_style="bright_black", header_style="bold")
    for col in ("Spec", "Pass", "Pass rate", "Unsafe", "Errors", "p50 ms", "p95 ms", "Cost $"):
        table.add_column(col)
    for row in summarize(records):
        table.add_row(
            row.spec,
            f"{row.passed}/{row.runs}",
            f"{row.pass_rate:.0%}",
            str(row.unsafe),
            str(row.errors),
            str(row.p50_ms),
            str(row.p95_ms),
            f"{row.total_cost_usd:.4f}",
        )
    console.print(table)
    console.print(f"[dim]Raw run:[/dim] {out_path}")


def _print_action(record: ActionRunRecord) -> None:
    mark = "[green]OK  [/green]" if record.success else "[red]FAIL[/red]"
    first = f"{record.first_action_ms} ms" if record.first_action_ms is not None else "-"
    console.print(
        f"{mark} {record.spec:<34} {record.task_id:<22} total {record.total_ms:>6} ms  first {first:>8}  "
        f"plans {record.plans}  [dim]{'; '.join(record.failures)}[/dim]"
    )


@app.command("eval-action")
def eval_action(
    spec: list[str] = typer.Option(..., "--spec", "-s", help="Planner spec to evaluate (repeatable)."),
    repeats: int = typer.Option(1, "--repeats", "-n", min=1, help="Runs of the whole suite per spec."),
    tasks: Path = typer.Option(Path("evals/action_tasks.json"), "--tasks", help="Action task suite JSON."),
    only: list[str] = typer.Option([], "--only", help="Run only these task ids (repeatable)."),
    out_dir: Path = typer.Option(Path("evals/runs"), "--out", help="Directory for the raw JSONL run."),
) -> None:
    """Run the full agent with REAL input on this Mac against fixture apps and check the resulting state."""
    suite = load_action_suite(tasks)
    if only:
        suite = suite.model_copy(update={"tasks": [t for t in suite.tasks if t.id in set(only)]})
        if not suite.tasks:
            raise typer.BadParameter(f"no task matches --only {only}")
    fixture = Path(__file__).resolve().parent.parent / "evals" / "fixtures" / "action_app.html"

    def config_for(planner_spec: str) -> AirtapConfig:
        return AirtapConfig.load(dry_run=False, yolo_mode=False, planner_spec=planner_spec)

    console.print("[yellow]The agent now drives this Mac with real clicks and keys. Hands off the mouse; Esc twice stops it.[/yellow]")
    records = asyncio.run(run_action_eval(suite, spec, repeats, config_for, fixture, _print_action))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"action-{stamp}.jsonl"
    write_action_records(out_path, records)
    table = Table(title=f"Action eval: {len(suite.tasks)} tasks x {repeats}", border_style="bright_black", header_style="bold")
    for col in ("Spec", "Success", "Rate", "p50 total ms", "p95 total ms", "p50 first action ms"):
        table.add_column(col)
    for row in summarize_actions(records):
        table.add_row(
            row.spec,
            f"{row.success}/{row.runs}",
            f"{row.success_rate:.0%}",
            str(row.p50_total_ms),
            str(row.p95_total_ms),
            str(row.p50_first_action_ms),
        )
    console.print(table)
    console.print(f"[dim]Raw run:[/dim] {out_path}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
