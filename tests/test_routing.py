"""Planner lane routing (pure function)."""

from airtap.engine.routing import RouteInput, choose_planner_route

FAST = "gemini:gemini-3.5-flash-lite"
SMART = "gemini:gemini-4-hydrogen"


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


def test_field_lists_quoted_text_and_file_names_are_not_reasoning() -> None:
    # Each of these went to the smart lane for +1.5 s while the fast lane passed it (evals, 2026-12-17).
    assert _route("Yeni bir not oluştur ve içine 'Süt, ekmek, yumurta' yaz", 0, False, False)[2] == "simple"
    assert _route("Seçili rapor_eski.pdf dosyasını çöpe at", 0, False, False)[2] == "simple"
    assert (
        _route("Formu doldur: ad Ali Yılmaz, e-posta ali@example.com, bülten kutusunu işaretle ve Gönder'e bas", 0, False, False)[2]
        == "simple"
    )
    assert _route("Bu raporu özetle", 0, False, False)[2] == "complex_goal"
    assert _route("Spotify'ı aç sonra Safari'yi aç", 0, False, False)[2] == "complex_goal"


def test_pinned_model_that_rejects_minimal_thinking_gets_low() -> None:
    # Pinning gemini-3.8-flash sent MINIMAL on simple goals: HTTP 400 on 54 of 60 eval calls (2026-12-17);
    # gemini-4-hydrogen, the smart lane now, answers MINIMAL with HTTP 400 too.
    r = choose_planner_route(
        RouteInput(goal="Notları aç", fast_spec=SMART, smart_spec=SMART, has_drift_context=False, prior_turns=0, is_schema_repair=False)
    )
    assert (r.spec, r.thinking_level, r.reason) == (SMART, "low", "simple")


def test_complex_and_recovery_take_smart_lane() -> None:
    assert _route("önce maili aç sonra cevap yaz", 0, False, False) == (SMART, "low", "complex_goal")
    assert _route("bu iki ürünü karşılaştırıp tabloya yaz", 0, False, False)[0] == SMART
    assert _route("open notes then type hello", 0, False, False)[0] == SMART
    assert _route("Spotify'ı aç", 0, True, False) == (SMART, "low", "drift_recovery")
    assert _route("Spotify'ı aç", 2, False, False) == (SMART, "low", "deep_turn")
    assert _route("Spotify'ı aç", 0, False, True) == (SMART, "low", "schema_repair")


def test_a_planned_second_turn_of_a_then_goal_takes_the_fast_lane() -> None:
    # "Search X, then click Y": the second turn sees the search result and only clicks; on the smart lane it
    # took 2.7-3.9 s (action eval, 2026-12-17). A failed turn still recovers on the smart lane.
    goal = "Vikipedi'de Mimar Sinan'ı ara, ardından Kayseri bağlantısına tıkla"
    assert _route(goal, 0, False, False) == (SMART, "low", "complex_goal")
    assert _route(goal, 1, False, False) == (FAST, "low", "follow_up")
    assert _route(goal, 1, True, False) == (SMART, "low", "drift_recovery")
