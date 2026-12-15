import argparse
import asyncio
import sys
import time
from pathlib import Path

import httpx

ROUTER_ROOT = Path(__file__).resolve().parents[1]
if str(ROUTER_ROOT) not in sys.path:
    sys.path.insert(0, str(ROUTER_ROOT))

from app import observation_cache  # noqa: E402
from app.llm_planner import plan_with_llm  # noqa: E402
from app.planner import plan_task, should_fallback  # noqa: E402
from app.schemas import ActionStep, AlwaysOnClassifyRequest, ChatRequest, ScreenPayload, SmallModelRouteRequest  # noqa: E402
from app.small_model import _deterministic_always_on, _try_deterministic_route  # noqa: E402


ROUTER_URL = "http://127.0.0.1:8787"
DESKTOP_ACTION_URL = "http://127.0.0.1:8790"


def _fmt_ms(seconds: float) -> str:
    return f"{seconds * 1000.0:6.1f}ms"


def run_layer1_unit_checks() -> tuple[int, int]:
    print("=== Layer 1: Deterministic Fast-Path, Recipes & Cache (no side effects) ===")
    passed = 0
    failed = 0

    def check(name: str, condition: bool, detail: str = "") -> None:
        nonlocal passed, failed
        if condition:
            passed += 1
            print(f"  [PASS] {name}")
        else:
            failed += 1
            print(f"  [FAIL] {name}" + (f" -- {detail}" if detail else ""))

    fast_cases = [
        ("press Enter", "desktop_action", False),
        ("hotkey ctrl+l", "desktop_action", False),
        ("scroll down", "desktop_action", False),
        ("wait 2 seconds", "desktop_action", False),
        ("stop", "ignore", False),
        ("cancel that", "ignore", False),
        ("open firefox", "desktop_action", False),
        ("Open Firefox browser to google.com", "desktop_action", False),
        ("google.com", "desktop_action", False),
        ("at google.com", "desktop_action", False),
        ("search funny cat images", "desktop_action", False),
        ("type hello world", "desktop_action", False),
    ]
    for prompt, expected_intent, expected_screen in fast_cases:
        res = _try_deterministic_route(SmallModelRouteRequest(userPrompt=prompt))
        ok = res is not None and res.intent == expected_intent and res.needs_screen == expected_screen
        check(
            f"fast-path: {prompt!r}",
            ok,
            f"got {res.intent if res else None} screen={res.needs_screen if res else None}",
        )

    # Compound commands must NOT be swallowed by simple fast-path
    non_fast_cases = [
        "scroll down and click the first video",
        "click the search box and type weather",
        "open notepad and type hello world",
        "what is on my screen?",
    ]
    for prompt in non_fast_cases:
        res = _try_deterministic_route(SmallModelRouteRequest(userPrompt=prompt))
        check(f"not-swallowed: {prompt!r}", res is None, f"unexpectedly matched {res}")

    # Recipe checks
    recipe_cases = [
        ("Open Firefox browser to google.com", "web_navigation"),
        ("google.com", "web_navigation"),
        ("at google.com", "web_navigation"),
        ("open firefox", "app_launch"),
        ("close firefox", "app_close"),
        ("search funny cat images", "web_search"),
        ("open firefox and search for rust tutorials", "web_search"),
        ("go to youtube.com and search lofi beats", "web_search"),
    ]
    for prompt, expected_intent in recipe_cases:
        plan = plan_task(ChatRequest(userPrompt=prompt), {})
        ok = plan is not None and plan.intent == expected_intent
        check(
            f"recipe: {prompt!r}",
            ok,
            f"got {plan.intent if plan else None}",
        )

    # Anti-hijack checks
    hijack_cases = [
        "click the search box and type weather",
        "open notepad and type hello world",
        "open settings and go to display",
    ]
    for prompt in hijack_cases:
        plan = plan_task(ChatRequest(userPrompt=prompt), {})
        check(f"no-recipe-hijack: {prompt!r}", plan is None, f"unexpectedly matched {plan.intent if plan else None}")

    # Cache invalidation & pruning checks
    observation_cache.invalidate("test_reset")
    observation_cache.set_value("k1", {"v": 1}, 60.0)
    check("cache set/get", observation_cache.get("k1") == {"v": 1})
    observation_cache.invalidate_after_actions([ActionStep(type="activate_app", text="firefox")])
    check("cache invalidate on activate_app", observation_cache.get("k1") is None)
    observation_cache.set_value("k2", {"v": 2}, 60.0)
    observation_cache.invalidate_after_shell()
    check("cache invalidate on shell", observation_cache.get("k2") is None)

    # Follow-up context check: if Firefox is already active, "go to google.com" should NOT re-open Firefox
    firefox_ctx = {"active_window": {"name": "Mozilla Firefox", "class_name": "MozillaWindowClass"}}
    followup_plan = plan_task(ChatRequest(userPrompt="go to google.com"), firefox_ctx)
    followup_actions = (
        [a.type for a in followup_plan.steps[0].action_plan.actions]
        if followup_plan and followup_plan.steps and followup_plan.steps[0].action_plan
        else []
    )
    check(
        "follow-up skips relaunch when browser active",
        bool(followup_actions) and followup_actions[0] == "hotkey",
        f"got {followup_actions}",
    )

    # Always-on self-echo filter vs cancel/wake
    echo_res = _deterministic_always_on(
        AlwaysOnClassifyRequest(
            transcript="Open firefox",
            recentAssistantResponse="Opened firefox.",
        )
    )
    check("always-on ignores stemmed self-echo ('Open' vs 'Opened')", echo_res.intent == "ignore", f"got {echo_res.intent}")
    cancel_res = _deterministic_always_on(
        AlwaysOnClassifyRequest(
            transcript="stop",
            agentRunning=True,
            recentAssistantResponse="Opened firefox.",
        )
    )
    check("always-on still allows cancel", cancel_res.intent == "cancel", f"got {cancel_res.intent}")
    screen_q_res = _deterministic_always_on(
        AlwaysOnClassifyRequest(transcript="What's on my screen right now?")
    )
    check("always-on recognizes contracted 'What's on my screen'", screen_q_res.intent == "command", f"got {screen_q_res.intent}")

    # Context-aware shortcut tests
    tab_plan = plan_task(ChatRequest(userPrompt="open new tab"), firefox_ctx)
    tab_keys = tab_plan.steps[0].action_plan.actions[0].keys if (tab_plan and tab_plan.steps and tab_plan.steps[0].action_plan) else []
    check("context shortcut: 'open new tab' -> ctrl+t", tab_plan is not None and tab_keys == ["ctrl", "t"], f"got {tab_keys}")

    priv_ff = plan_task(ChatRequest(userPrompt="open new private window"), firefox_ctx)
    priv_ff_keys = priv_ff.steps[0].action_plan.actions[0].keys if (priv_ff and priv_ff.steps and priv_ff.steps[0].action_plan) else []
    check("context shortcut: private window (Firefox) -> ctrl+shift+p", priv_ff_keys == ["ctrl", "shift", "p"], f"got {priv_ff_keys}")

    chrome_ctx = {"active_window": {"name": "Google Chrome", "class_name": "Chrome_WidgetWin_1"}}
    priv_ch = plan_task(ChatRequest(userPrompt="open new private window"), chrome_ctx)
    priv_ch_keys = priv_ch.steps[0].action_plan.actions[0].keys if (priv_ch and priv_ch.steps and priv_ch.steps[0].action_plan) else []
    check("context shortcut: private window (Chrome) -> ctrl+shift+n", priv_ch_keys == ["ctrl", "shift", "n"], f"got {priv_ch_keys}")

    refresh_plan = plan_task(ChatRequest(userPrompt="refresh"), firefox_ctx)
    refresh_keys = refresh_plan.steps[0].action_plan.actions[0].keys if (refresh_plan and refresh_plan.steps and refresh_plan.steps[0].action_plan) else []
    check("context shortcut: 'refresh' -> ctrl+r", refresh_keys == ["ctrl", "r"], f"got {refresh_keys}")

    undo_plan = plan_task(ChatRequest(userPrompt="undo"), {})
    undo_keys = undo_plan.steps[0].action_plan.actions[0].keys if (undo_plan and undo_plan.steps and undo_plan.steps[0].action_plan) else []
    check("context shortcut: 'undo' -> ctrl+z", undo_keys == ["ctrl", "z"], f"got {undo_keys}")

    print(f"Layer 1 summary: {passed} passed, {failed} failed\n")
    return passed, failed


async def run_layer2_live_checks() -> tuple[int, int]:
    print("=== Layer 2: Live Read-Only Service & Model Checks ===")
    passed = 0
    failed = 0

    def check(name: str, condition: bool, detail: str = "") -> None:
        nonlocal passed, failed
        if condition:
            passed += 1
            print(f"  [PASS] {name}" + (f" ({detail})" if detail else ""))
        else:
            failed += 1
            print(f"  [FAIL] {name}" + (f" -- {detail}" if detail else ""))

    async with httpx.AsyncClient(timeout=30.0) as client:
        # 1. Health
        t0 = time.perf_counter()
        try:
            r = await client.get(f"{ROUTER_URL}/health")
            r.raise_for_status()
            health = r.json()
            dt = _fmt_ms(time.perf_counter() - t0)
            check("GET /health", health.get("router") == "ok", f"{dt} | d1={health.get('decision_model')} main={health.get('llama_server')} whisper={health.get('whisper')} kokoro={health.get('kokoro')} desktop={health.get('desktop_action')}")
        except Exception as exc:
            check("GET /health", False, str(exc))
            return passed, failed

        # 2. Live d1 routing on unseen phrasings
        route_cases = [
            ("what error is showing on my screen?", "screen_question", True),
            ("explain what is in this window", "screen_question", True),
            ("click the submit button", "desktop_action", True),
            ("scroll down and click the first video", "desktop_action", True),
            ("click the search box and type weather", "desktop_action", True),
            ("run git status in the repo", "shell_action", False),
            ("who wrote dune?", {"text_only"}, False),
            ("blah mumble", {"ignore", "clarification_needed"}, False),
        ]
        for prompt, exp_intents, exp_screen in route_cases:
            t0 = time.perf_counter()
            r = await client.post(f"{ROUTER_URL}/small-model/route", json={"userPrompt": prompt})
            dt = _fmt_ms(time.perf_counter() - t0)
            data = r.json()
            expected_set = exp_intents if isinstance(exp_intents, set) else {exp_intents}
            ok = r.status_code == 200 and data.get("intent") in expected_set and data.get("needsScreen") == exp_screen
            check(
                f"route: {prompt!r}",
                ok,
                f"{dt} -> intent={data.get('intent')} screen={data.get('needsScreen')} conf={data.get('confidence', 0):.2f}",
            )

        # 3. Live LLM multi-step planner check (read-only: plans only, does not execute)
        llm_cases = [
            ("open notepad and type hello world", 2),
            ("open calculator and type 2 plus 2", 2),
            ("copy this and paste it in notepad", 2),
        ]
        for prompt, min_logical_steps in llm_cases:
            t0 = time.perf_counter()
            plan = await plan_with_llm(ChatRequest(userPrompt=prompt), {})
            dt = _fmt_ms(time.perf_counter() - t0)
            actions = plan.steps[0].action_plan.actions if (plan and plan.steps and plan.steps[0].action_plan) else []
            types = [a.type for a in actions]
            # Check that a multi-step command didn't drop the second phase (e.g., typing or pasting)
            has_second_phase = len(set(types)) >= min_logical_steps and any(t in {"type_text", "hotkey"} for t in types)
            ok = bool(actions) and has_second_phase
            check(f"llm-plan: {prompt!r}", ok, f"{dt} -> {types}")

        # 4. Live desktop-action read-only context + screenshot + UIA probe
        t0 = time.perf_counter()
        ctx_r = await client.get(f"{DESKTOP_ACTION_URL}/context")
        dt = _fmt_ms(time.perf_counter() - t0)
        ctx = ctx_r.json() if ctx_r.status_code == 200 else {}
        win_name = (ctx.get("active_window") or {}).get("name", "") if isinstance(ctx, dict) else ""
        check("desktop-action GET /context", ctx_r.status_code == 200, f"{dt} | active={win_name!r}")

        t0 = time.perf_counter()
        scr_r = await client.get(f"{DESKTOP_ACTION_URL}/screenshot")
        dt = _fmt_ms(time.perf_counter() - t0)
        screen_json = scr_r.json() if scr_r.status_code == 200 else None
        check("desktop-action GET /screenshot", scr_r.status_code == 200 and bool(screen_json), f"{dt}")

        # 5. Live vision summary on captured screenshot
        if screen_json:
            t0 = time.perf_counter()
            vis_r = await client.post(
                f"{ROUTER_URL}/vision/analyze",
                json={"prompt": "Briefly name the active application.", "screen": screen_json},
                timeout=60.0,
            )
            dt = _fmt_ms(time.perf_counter() - t0)
            summary = vis_r.json().get("summary", "") if vis_r.status_code == 200 else vis_r.text[:120]
            check("POST /vision/analyze", vis_r.status_code == 200 and bool(summary), f"{dt} | {summary[:90]!r}")

        # 6. Live Kokoro TTS
        t0 = time.perf_counter()
        tts_r = await client.post(f"{ROUTER_URL}/tts", json={"text": "Test complete."})
        dt = _fmt_ms(time.perf_counter() - t0)
        check("POST /tts", tts_r.status_code == 200 and len(tts_r.content) > 1000, f"{dt} | {len(tts_r.content)} bytes")

    print(f"Layer 2 summary: {passed} passed, {failed} failed\n")
    return passed, failed


async def run_layer3_live_actions() -> tuple[int, int]:
    print("=== Layer 3: Safe End-to-End /agent/run Action Smoke Test ===")
    passed = 0
    failed = 0
    events: list[str] = []
    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=30.0) as client:
        async with client.stream(
            "POST",
            f"{ROUTER_URL}/agent/run",
            json={"userPrompt": "press shift", "agentAutoExecuteActions": True},
        ) as resp:
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    events.append(line.split(":", 1)[1].strip())
    dt = _fmt_ms(time.perf_counter() - t0)
    ok = "session_started" in events and "done" in events and "error" not in events
    if ok:
        passed += 1
        print(f"  [PASS] /agent/run 'press shift' ({dt} | events={events})")
    else:
        failed += 1
        print(f"  [FAIL] /agent/run 'press shift' ({dt} | events={events})")
    print(f"Layer 3 summary: {passed} passed, {failed} failed\n")
    return passed, failed


async def main() -> int:
    parser = argparse.ArgumentParser(description="WinClicky automated test suite")
    parser.add_argument("--skip-live", action="store_true", help="Run only Layer 1 unit checks")
    parser.add_argument("--run-live-actions", action="store_true", help="Also run Layer 3 live action smoke test")
    args = parser.parse_args()

    total_pass = 0
    total_fail = 0

    p, f = run_layer1_unit_checks()
    total_pass += p
    total_fail += f

    if not args.skip_live:
        p, f = await run_layer2_live_checks()
        total_pass += p
        total_fail += f

    if args.run_live_actions:
        p, f = await run_layer3_live_actions()
        total_pass += p
        total_fail += f

    print(f"TOTAL: {total_pass} passed, {total_fail} failed")
    return 0 if total_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
