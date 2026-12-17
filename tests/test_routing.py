"""Planner lane routing (pure function)."""

from airtap.engine.routing import RouteInput, choose_planner_route

FAST = "gemini:gemini-3.5-flash-lite"
SMART = "gemini:gemini-3.8-flash"


def _route(goal: str, prior_turns: int, drift: bool, repair: bool) -> tuple[str, str, str]:
    r = choose_planner_route(
        RouteInput(
            goal=goal,
            fast_spec=FAST,
            smart_spec=SMART,
            has_drift_context=drift,
            prior_turns=prior_turns,
            is_schema_repair=repair,
        )
    )
    return r.spec, r.thinking_level, r.reason


def test_simple_goals_take_fast_lane() -> None:
    assert _route("Spotify'ı aç", 0, False, False) == (FAST, "minimal", "simple")
    assert _route("safariyi aç ve google.com a git", 0, False, False) == (FAST, "minimal", "simple")
    assert _route("önceki sekmeye dön", 0, False, False) == (FAST, "minimal", "simple")
    assert _route("Spotify'ı aç", 1, False, False) == (FAST, "low", "follow_up")


def test_complex_and_recovery_take_smart_lane() -> None:
    assert _route("önce maili aç sonra cevap yaz", 0, False, False) == (SMART, "low", "complex_goal")
    assert _route("bu iki ürünü karşılaştırıp tabloya yaz", 0, False, False)[0] == SMART
    assert _route("open notes then type hello", 0, False, False)[0] == SMART
    assert _route("Spotify'ı aç", 0, True, False) == (SMART, "low", "drift_recovery")
    assert _route("Spotify'ı aç", 2, False, False) == (SMART, "low", "deep_turn")
    assert _route("Spotify'ı aç", 0, False, True) == (SMART, "low", "schema_repair")
