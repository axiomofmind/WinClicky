from pydantic import BaseModel, ConfigDict, Field


class Point(BaseModel):
    x: float
    y: float
    label: str | None = None


class Box(BaseModel):
    x1: float
    y1: float
    x2: float
    y2: float
    label: str | None = None


class ScreenPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    label: str = "screen 1"
    mime_type: str = Field(default="image/jpeg", alias="mimeType")
    base64: str
    is_cursor_screen: bool = Field(default=True, alias="isCursorScreen")
    screen_number: int = Field(default=1, alias="screenNumber")
    screenshot_width_pixels: int = Field(alias="screenshotWidthPixels")
    screenshot_height_pixels: int = Field(alias="screenshotHeightPixels")


class TtsRequest(BaseModel):
    text: str
    voice: str | None = None
    speed: float | None = None
    lang: str = "en-us"


class LocateRequest(BaseModel):
    target: str
    image_base64: str
    mode: str = "gui_point"
    mime_type: str = "image/jpeg"
    generation_mode: str = "hybrid"
    max_new_tokens: int | None = None
    temperature: float | None = None


class LocateResult(BaseModel):
    target: str
    mode: str
    points: list[Point] = []
    boxes: list[Box] = []
    display_target: str = Field(default="", alias="displayTarget")
    raw_answer: str = ""
    elapsed_seconds: float | None = None


class VisionAnalyzeRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    prompt: str
    screen: ScreenPayload
    max_tokens: int | None = Field(default=None, alias="maxTokens")
    temperature: float | None = None


class VisionAnalyzeResponse(BaseModel):
    summary: str
    model: str
    elapsed_seconds: float | None = None


class ActionStep(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    type: str
    x: float | None = None
    y: float | None = None
    start_x: float | None = Field(default=None, alias="startX")
    start_y: float | None = Field(default=None, alias="startY")
    end_x: float | None = Field(default=None, alias="endX")
    end_y: float | None = Field(default=None, alias="endY")
    delta_x: float | None = Field(default=None, alias="deltaX")
    delta_y: float | None = Field(default=None, alias="deltaY")
    button: str = "left"
    text: str | None = None
    key: str | None = None
    keys: list[str] = []
    amount: int | None = None
    duration_ms: int | None = Field(default=None, alias="durationMs")
    label: str | None = None


class ActionPlan(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    summary: str = ""
    actions: list[ActionStep] = []
    requires_confirmation: bool = Field(default=False, alias="requiresConfirmation")
    coordinate_space: str = Field(default="screenshot", alias="coordinateSpace")
    refusal: str | None = None
    source: str = "router"


class TaskStep(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    type: str
    label: str = ""
    query: str = ""
    app: str = ""
    wait_ms: int = Field(default=0, alias="waitMs")
    action_plan: ActionPlan | None = Field(default=None, alias="actionPlan")


class TaskPlan(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    goal: str = ""
    intent: str = ""
    confidence: float = 0.0
    status_text: str = Field(default="", alias="statusText")
    steps: list[TaskStep] = []
    fallback_reason: str = Field(default="", alias="fallbackReason")


class RunActionRequest(BaseModel):
    plan: ActionPlan


class RunActionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    status: str
    message: str = ""
    executed_actions: int = Field(default=0, alias="executedActions")


class UiControl(BaseModel):
    name: str = ""
    control_type: str = ""
    automation_id: str = ""
    class_name: str = ""
    bounds: list[int] = []
    center_x: float | None = None
    center_y: float | None = None
    score: int = 0


class FindControlRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    query: str
    control_types: list[str] = Field(default_factory=list, alias="controlTypes")
    max_depth: int = Field(default=8, alias="maxDepth")
    max_results: int = Field(default=5, alias="maxResults")


class FindControlResponse(BaseModel):
    found: bool
    query: str
    control: UiControl | None = None
    matches: list[UiControl] = []


class ConversationTurn(BaseModel):
    user: str = ""
    assistant: str = ""


class AgentContext(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    active_task_summary: str = Field(default="", alias="activeTaskSummary")
    last_transcript: str = Field(default="", alias="lastTranscript")
    last_screenshot: str = Field(default="", alias="lastScreenshot")
    last_action_result: str = Field(default="", alias="lastActionResult")
    last_shell_result: str = Field(default="", alias="lastShellResult")
    last_click_x: float | None = Field(default=None, alias="lastClickX")
    last_click_y: float | None = Field(default=None, alias="lastClickY")
    last_working_window_left: float | None = Field(default=None, alias="lastWorkingWindowLeft")
    last_working_window_top: float | None = Field(default=None, alias="lastWorkingWindowTop")
    last_working_window_right: float | None = Field(default=None, alias="lastWorkingWindowRight")
    last_working_window_bottom: float | None = Field(default=None, alias="lastWorkingWindowBottom")


class ChatRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    system_prompt: str | None = Field(default=None, alias="systemPrompt")
    user_prompt: str = Field(alias="userPrompt")
    conversation_history: list[ConversationTurn] = Field(
        default_factory=list,
        alias="conversationHistory",
    )
    screens: list[ScreenPayload] = []
    stream: bool = False
    locate_target: str | None = Field(default=None, alias="locateTarget")
    use_locate: bool = Field(default=True, alias="useLocate")
    agent_context: AgentContext = Field(default_factory=AgentContext, alias="agentContext")
    agent_auto_execute_actions: bool = Field(default=False, alias="agentAutoExecuteActions")
    agent_max_steps: int = Field(default=5, alias="agentMaxSteps")
    route: "SmallModelRouteResponse | None" = None


class ChatResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    text: str
    spoken_text: str
    point: Point | None = None
    locate: LocateResult | None = None
    vision: VisionAnalyzeResponse | None = None
    action_plan: ActionPlan | None = Field(default=None, alias="actionPlan")
    raw_model_text: str = ""


class SmallModelRouteRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user_prompt: str = Field(alias="userPrompt")
    transcript: str = ""
    screen_available: bool = Field(default=False, alias="screenAvailable")
    active_window: str = Field(default="", alias="activeWindow")


class SmallModelRouteResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    intent: str = "clarification_needed"
    cleaned_user_request: str = Field(default="", alias="cleanedUserRequest")
    needs_screen: bool = Field(default=False, alias="needsScreen")
    needs_locate: bool = Field(default=False, alias="needsLocate")
    needs_uia: bool = Field(default=False, alias="needsUia")
    needs_vision: bool = Field(default=False, alias="needsVision")
    target: str = ""
    typed_text: str = Field(default="", alias="typedText")
    key: str = ""
    confidence: float = 0.0
    status_text: str = Field(default="", alias="statusText")
    raw_model_text: str = Field(default="", alias="rawModelText")


class AlwaysOnClassifyRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    transcript: str = ""
    agent_running: bool = Field(default=False, alias="agentRunning")
    wake_window_active: bool = Field(default=False, alias="wakeWindowActive")
    active_task_summary: str = Field(default="", alias="activeTaskSummary")
    recent_assistant_response: str = Field(default="", alias="recentAssistantResponse")


class AlwaysOnClassifyResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    intent: str = "ignore"
    cleaned_command: str = Field(default="", alias="cleanedCommand")
    confidence: float = 0.0
    status_text: str = Field(default="", alias="statusText")
    raw_model_text: str = Field(default="", alias="rawModelText")


class AgentEvent(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    type: str
    session_id: str = Field(alias="sessionId")
    message: str = ""
    data: dict[str, object] = {}


ChatRequest.model_rebuild()
