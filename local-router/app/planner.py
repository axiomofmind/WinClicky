import re
from urllib.parse import quote_plus

from .schemas import ActionPlan, ActionStep, ChatRequest, TaskPlan, TaskStep


BROWSER_RE = re.compile(r"\b(firefox|chrome|edge|browser)\b", re.IGNORECASE)


def plan_task(request: ChatRequest, desktop_context: dict[str, object] | None = None) -> TaskPlan | None:
    prompt = request.user_prompt.strip()
    active_window = _active_window_text(desktop_context)
    context_plan = _plan_context_shortcut(prompt, active_window)
    if context_plan is not None:
        return context_plan

    navigation_url = _extract_navigation_url(prompt)
    query = _extract_web_search_query(prompt)
    app_launch = _extract_app_launch(prompt)
    app_close = _extract_app_close(prompt)
    if not query and not navigation_url and not app_launch and not app_close:
        return None

    browser_requested = _requested_browser(prompt)
    browser_active = bool(re.search(r"\b(firefox|chrome|edge|browser)\b", active_window, re.IGNORECASE))
    if (navigation_url or query) and not browser_active and not browser_requested:
        browser_requested = "firefox"
    should_activate_browser = bool(browser_requested and browser_requested not in active_window.lower())
    if not browser_active and browser_requested:
        should_activate_browser = True

    actions: list[ActionStep] = []
    steps: list[TaskStep] = []

    if app_close and not navigation_url and not query:
        close_actions = [
            ActionStep(type="activate_app", text=app_close, label=f"activate {app_close}"),
            ActionStep(
                type="wait_for",
                text=f"active window contains {app_close}",
                duration_ms=1500,
                label=f"wait for {app_close}",
            ),
            ActionStep(type="hotkey", keys=["alt", "f4"], label=f"close {app_close}"),
        ]
        action_plan = _action_plan(close_actions, f"Close {app_close}.")
        return TaskPlan(
            goal=f"Close {app_close}.",
            intent="app_close",
            confidence=0.9,
            statusText=f"I am closing {app_close}.",
            steps=[
                TaskStep(
                    type="close_app",
                    label=f"Close {app_close}",
                    app=app_close,
                    actionPlan=action_plan,
                ),
            ],
        )

    if app_launch and not navigation_url and not query:
        launch_actions = _app_launch_actions(app_launch)
        action_plan = _action_plan(launch_actions, f"Open {app_launch}.")
        return TaskPlan(
            goal=f"Open {app_launch}.",
            intent="app_launch",
            confidence=0.9,
            statusText=f"I am opening {app_launch}.",
            steps=[
                TaskStep(
                    type="open_app",
                    label=f"Open {app_launch}",
                    app=app_launch,
                    actionPlan=action_plan,
                ),
            ],
        )

    if should_activate_browser:
        app = browser_requested or "firefox"
        activation_actions = _app_launch_actions(app)
        steps.append(
            TaskStep(
                type="activate_browser",
                label=f"Activate {app}",
                app=app,
                actionPlan=_action_plan(activation_actions, "Activate browser."),
            )
        )
        actions.extend(activation_actions)

    if navigation_url and not query:
        navigation_actions = [
            ActionStep(type="hotkey", keys=["ctrl", "l"], label="focus address bar"),
            ActionStep(type="type_text", text=navigation_url, label=f'type "{navigation_url}"'),
            ActionStep(type="press", key="enter", label="press Enter"),
            ActionStep(
                type="wait_for",
                text="document control appears",
                duration_ms=3500,
                label="wait for page readiness",
            ),
        ]
        actions.extend(navigation_actions)
        steps.extend(
            [
                TaskStep(type="focus_address_bar", label="Focus browser address bar"),
                TaskStep(type="navigate_to_url", label=f"Go to {navigation_url}", query=navigation_url),
                TaskStep(type="wait_for_page", label="Wait for page to load", waitMs=3500),
                TaskStep(type="final_answer", label="Confirm navigation", query=navigation_url),
            ]
        )
        action_plan = _action_plan(actions, f"Go to {navigation_url}.")
        if steps:
            steps[0].action_plan = action_plan
        return TaskPlan(
            goal=f"Open {navigation_url} in the browser.",
            intent="web_navigation",
            confidence=0.9,
            statusText=f"I am opening {navigation_url}.",
            steps=steps,
        )

    search_url = _google_search_url(query)
    search_actions = [
        ActionStep(type="hotkey", keys=["ctrl", "l"], label="focus address bar"),
        ActionStep(type="type_text", text=search_url, label=f'type Google search for "{query}"'),
        ActionStep(type="press", key="enter", label="press Enter"),
    ]
    actions.extend(search_actions)
    steps.extend(
        [
            TaskStep(type="focus_address_bar", label="Focus browser address bar"),
            TaskStep(type="web_search", label=f'Search web for "{query}"', query=query),
            TaskStep(type="wait_for_page", label="Wait for page results", waitMs=3500),
            TaskStep(type="observe_screen", label="Read search results with Gemma", query=query),
            TaskStep(type="final_answer", label="Answer from observed screen", query=query),
        ]
    )
    actions.append(
        ActionStep(
            type="wait_for",
            text="document control appears",
            duration_ms=3500,
            label="wait for results readiness",
        )
    )

    action_plan = _action_plan(actions, f'Search the web for "{query}".')
    if steps:
        steps[0].action_plan = action_plan

    return TaskPlan(
        goal=f'Search the web for "{query}" and answer from the result page.',
        intent="web_search",
        confidence=0.88,
        statusText=f'I am searching for {query}.',
        steps=steps,
    )


def executable_action_plan(task_plan: TaskPlan) -> ActionPlan | None:
    for step in task_plan.steps:
        if step.action_plan and step.action_plan.actions:
            return step.action_plan
    return None


def should_fallback(task_plan: TaskPlan | None, min_confidence: float = 0.75) -> bool:
    return task_plan is None or task_plan.confidence < min_confidence


def _action_plan(actions: list[ActionStep], summary: str) -> ActionPlan:
    return ActionPlan(
        summary=summary,
        actions=actions,
        requiresConfirmation=False,
        coordinateSpace="screen",
        source="router-task-recipe",
    )


def _app_launch_actions(app: str) -> list[ActionStep]:
    return [
        ActionStep(type="launch_app", text=app, label=f"launch {app}"),
        ActionStep(
            type="wait_for",
            text=f"active window contains {app}",
            duration_ms=3500,
            label="wait for app window",
        ),
    ]


def _google_search_url(query: str) -> str:
    return f"https://www.google.com/search?q={quote_plus(query)}"


def _extract_web_search_query(prompt: str) -> str:
    text = prompt.strip().strip(" .")
    patterns = [
        r"^\s*search\s+(?:google(?:\.com)?|the\s+web)\s+for\s+(.+)$",
        r"^\s*(?:check|look\s+up|lookup|find)\s+(.+?)\s+(?:on|with|using)\s+(?:google(?:\.com)?|the\s+web)$",
        r"^\s*search\s+(youtube)\s+for\s+(.+)$",
        r"^\s*(?:go\s+to|open|navigate\s+to)\s+(?:www\.)?(youtube)\.com\s+(?:and|then)\s+(?:search|find|look\s+up)(?:\s+for)?\s+(.+)$",
        r"^\s*open\s+(?:firefox|chrome|edge|browser)\s+and\s+search\s+(.+)$",
        r"^\s*(?:check|look\s+up|lookup|find)\s+(?:google\s+)?(?:for\s+)?(.+?)\s+(?:on|with|using)\s+google$",
        r"^\s*(?:check|look\s+up|lookup|find)\s+google\s+(?:for\s+)?(.+)$",
        r"^\s*(?:go\s+to|open)\s+google\.com\s+(?:and|then)\s+(?:check|look\s+up|lookup|find|search\s+for)\s+(.+)$",
        r"^\s*(?:click|open)\s+(?:on\s+)?(?:the\s+)?(?:firefox|chrome|edge|browser)(?:\s+browser)?\s+(?:and|then)\s+go\s+to\s+google\.com\s+(?:and|then)\s+(?:check|look\s+up|lookup|find|search\s+for)\s+(.+)$",
        r"^\s*google\s+(.+)$",
        r"^\s*(?:web\s+)?search\s+(?:for\s+)?(.+)$",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            continue
        if len(match.groups()) == 2 and match.group(1).lower() == "youtube":
            return f"site:youtube.com {match.group(2).strip()}"
        query = match.group(match.lastindex or 1).strip()
        maps_match = re.search(r"^\s*maps\s+for\s+(.+)$", query, re.IGNORECASE)
        if maps_match:
            query = f"{maps_match.group(1).strip()} map"
        else:
            query = re.sub(r"^for\s+", "", query, flags=re.IGNORECASE).strip()
        return query[:200]

    return ""


def _extract_navigation_url(prompt: str) -> str:
    text = prompt.strip().strip(" .")
    url_pattern = r"((?:https?://)?(?:www\.)?[a-z0-9.-]+\.[a-z]{2,}(?:/[\w\-./?%&=#]*)?)"
    patterns = [
        rf"\b(?:go\s+to|open|navigate\s+to)\s+{url_pattern}",
        rf"\b(?:open|click)\s+(?:on\s+)?(?:the\s+)?(?:firefox|chrome|edge|browser)(?:\s+browser)?\s+(?:(?:and|then)\s+)?(?:go\s+)?to\s+{url_pattern}",
        rf"\b(?:open|click)\s+(?:on\s+)?(?:the\s+)?(?:firefox|chrome|edge|browser)(?:\s+browser)?\s+(?:(?:and|then)\s+)?type\s+(?:in\s+|into\s+)?{url_pattern}",
        rf"\b(?:url|u\s*r\s*l|d\s*u\s*r\s*l|address|location)\s+bar\b.*\btype\s+(?:in\s+)?{url_pattern}",
        rf"\btype\s+(?:in\s+)?{url_pattern}\s+(?:in|into|on)\s+(?:the\s+)?(?:url|u\s*r\s*l|address|location)\s+bar\b",
        rf"^(?:(?:at|to|visit)\s+)?{url_pattern}$",
    ]
    url = ""
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            url = match.group(1).strip().lower()
            break

    if not url:
        return ""

    if not url.startswith(("http://", "https://")):
        return url
    return re.sub(r"^https?://", "", url)


def _extract_app_launch(prompt: str) -> str:
    text = prompt.strip().strip(" .")
    if _extract_navigation_url(text) or _extract_web_search_query(text):
        return ""
    if re.search(r"\b(and|then|to|for|with|in|into|on)\b", text, re.IGNORECASE):
        return ""
    match = re.search(r"^\s*(?:open|launch|start)\s+(?:the\s+)?([a-z][a-z0-9 ._-]{1,32})\s*$", text, re.IGNORECASE)
    if not match:
        return ""
    app = _normalize_app_launch_name(match.group(1))
    blocked = {
        "file",
        "folder",
        "tab",
        "new tab",
        "window",
        "new window",
        "private window",
        "incognito",
        "incognito window",
        "link",
        "button",
        "menu",
        "settings page",
    }
    if app in blocked or "." in app:
        return ""
    return app


def _plan_context_shortcut(prompt: str, active_window: str) -> TaskPlan | None:
    text = prompt.strip().strip(" .?!").lower()
    if not text:
        return None

    is_firefox = "firefox" in active_window.lower()

    shortcut_rules: list[tuple[str, list[str], str, str]] = [
        (r"^(?:open\s+)?(?:a\s+)?new\s+tab$", ["ctrl", "t"], "Open a new tab.", "Opened a new tab."),
        (r"^close\s+(?:this\s+|the\s+)?tab$", ["ctrl", "w"], "Close the current tab.", "Closed tab."),
        (r"^reopen\s+(?:the\s+)?(?:last\s+|closed\s+)?tab$", ["ctrl", "shift", "t"], "Reopen closed tab.", "Reopened tab."),
        (r"^(?:go\s+to\s+|switch\s+to\s+)?next\s+tab$", ["ctrl", "tab"], "Switch to next tab.", "Switched to next tab."),
        (r"^(?:go\s+to\s+|switch\s+to\s+)?(?:previous|prev|last)\s+tab$", ["ctrl", "shift", "tab"], "Switch to previous tab.", "Switched to previous tab."),
        (r"^(?:refresh|reload)(?:\s+(?:this\s+|the\s+)?page)?$", ["ctrl", "r"], "Refresh page.", "Refreshed."),
        (r"^(?:go\s+)?back(?:\s+a\s+page)?$", ["alt", "left"], "Go back.", "Went back."),
        (r"^(?:go\s+)?forward(?:\s+a\s+page)?$", ["alt", "right"], "Go forward.", "Went forward."),
        (
            r"^(?:open\s+)?(?:a\s+)?(?:new\s+)?(?:private|incognito)(?:\s+window|\s+tab)?$",
            ["ctrl", "shift", "p"] if is_firefox else ["ctrl", "shift", "n"],
            "Open a private window.",
            "Opened a private window.",
        ),
        (r"^(?:open\s+)?(?:a\s+)?new\s+window$", ["ctrl", "n"], "Open a new window.", "Opened a new window."),
        (r"^close\s+(?:this\s+|the\s+)?window$", ["alt", "f4"], "Close active window.", "Closed window."),
        (r"^(?:switch|next)\s+window$", ["alt", "tab"], "Switch window.", "Switched window."),
        (r"^maximize(?:\s+(?:this\s+|the\s+)?window)?$", ["win", "up"], "Maximize window.", "Maximized window."),
        (r"^minimize(?:\s+(?:this\s+|the\s+)?window)?$", ["win", "down"], "Minimize window.", "Minimized window."),
        (r"^copy(?:\s+that|\s+this)?$", ["ctrl", "c"], "Copy selection.", "Copied."),
        (r"^paste(?:\s+that|\s+this)?$", ["ctrl", "v"], "Paste clipboard.", "Pasted."),
        (r"^cut(?:\s+that|\s+this)?$", ["ctrl", "x"], "Cut selection.", "Cut."),
        (r"^undo(?:\s+that)?$", ["ctrl", "z"], "Undo.", "Undid."),
        (r"^redo(?:\s+that)?$", ["ctrl", "y"], "Redo.", "Redid."),
        (r"^select\s+all$", ["ctrl", "a"], "Select all.", "Selected all."),
        (r"^save(?:\s+(?:this|file))?$", ["ctrl", "s"], "Save.", "Saved."),
        (r"^find(?:\s+on\s+page)?$", ["ctrl", "f"], "Open find.", "Opened find."),
    ]

    for pattern, keys, label, spoken in shortcut_rules:
        if re.match(pattern, text, re.IGNORECASE):
            plan = _action_plan([ActionStep(type="hotkey", keys=keys, label=label)], label)
            return TaskPlan(
                goal=spoken,
                intent="context_shortcut",
                confidence=0.95,
                statusText=spoken,
                steps=[TaskStep(type="context_shortcut", label=label, actionPlan=plan)],
            )

    return None


def _extract_app_close(prompt: str) -> str:
    text = prompt.strip().strip(" .")
    match = re.search(
        r"^\s*(?:close|quit|exit)\s+(?:the\s+)?([a-z][a-z0-9 ._-]{1,40})\s*$",
        text,
        re.IGNORECASE,
    )
    if not match:
        return ""
    app = _normalize_app_launch_name(match.group(1))
    blocked = {"file", "folder", "tab", "link", "button", "menu", "settings page"}
    if app in blocked:
        return ""
    return app


def _normalize_app_launch_name(value: str) -> str:
    app = _clean_query_fragment(value).lower()
    app = re.sub(r"\s+(?:browser|app|application|program)$", "", app, flags=re.IGNORECASE).strip()
    aliases = {
        "browser": "firefox",
        "fire fox": "firefox",
        "mozilla firefox": "firefox",
        "google chrome": "chrome",
        "microsoft edge": "edge",
    }
    return aliases.get(app, app)


def _active_window_matches_app(active_window: str, app: str) -> bool:
    normalized_window = re.sub(r"\s+", " ", active_window.lower()).strip()
    normalized_app = _normalize_app_launch_name(app)
    if not normalized_window or not normalized_app:
        return False
    if normalized_app == "firefox":
        return "firefox" in normalized_window or "mozilla" in normalized_window
    if normalized_app == "chrome":
        return "chrome" in normalized_window
    if normalized_app == "edge":
        return "edge" in normalized_window or "msedge" in normalized_window
    if normalized_app == "browser":
        return bool(re.search(r"\b(firefox|chrome|edge|browser)\b", normalized_window))
    return normalized_app in normalized_window


def _clean_query_fragment(value: str) -> str:
    value = value.strip(" .,:;\"'")
    value = re.sub(r"^(?:the|a|an)\s+", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\s+(?:please|thanks|thank you)$", "", value, flags=re.IGNORECASE).strip()
    return value[:180]


def _requested_browser(prompt: str) -> str:
    match = BROWSER_RE.search(prompt)
    if not match:
        return ""
    value = match.group(1).lower()
    return "firefox" if value == "browser" else value


def _active_window_text(desktop_context: dict[str, object] | None) -> str:
    if not desktop_context:
        return ""
    active_window = desktop_context.get("active_window")
    if not isinstance(active_window, dict):
        return ""
    return " ".join(
        str(active_window.get(key) or "")
        for key in ("name", "class_name", "automation_id", "control_type")
    )
