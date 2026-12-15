import re


THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think>\s*", re.IGNORECASE | re.DOTALL)
THINK_START_RE = re.compile(r"<think\b[^>]*>", re.IGNORECASE)
FINAL_PREFIX_RE = re.compile(r"^(?:final answer|answer)\s*:\s*", re.IGNORECASE)
REASONING_LINE_RE = re.compile(
    r"^\s*(?:"
    r"we need|i need|the user|we have|i should|according to|thus|therefore|so we|"
    r"let's|first,|since|because|the instruction|that means"
    r")\b",
    re.IGNORECASE,
)


def clean_model_text(text: str) -> str:
    original = text.strip()
    cleaned = THINK_BLOCK_RE.sub("", original).strip()

    if "</think>" in cleaned.lower():
        cleaned = re.split(r"</think>", cleaned, flags=re.IGNORECASE)[-1].strip()

    if THINK_START_RE.search(cleaned):
        think_match = THINK_START_RE.search(cleaned)
        before_think = cleaned[: think_match.start()].strip() if think_match else ""
        after_think = cleaned[think_match.end() :].strip() if think_match else cleaned
        final_match = re.search(r"(?:final answer|answer)\s*:\s*(.+)$", after_think, re.IGNORECASE | re.DOTALL)
        if final_match:
            cleaned = final_match.group(1).strip()
        elif before_think:
            cleaned = before_think
        else:
            cleaned = ""

    cleaned = _remove_reasoning_preamble(cleaned)
    cleaned = FINAL_PREFIX_RE.sub("", cleaned).strip()
    return cleaned.strip()


def clean_spoken_text(text: str) -> str:
    cleaned = clean_model_text(text)
    return cleaned.replace("<|im_end|>", "").strip()


def _remove_reasoning_preamble(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return text.strip()

    if any(REASONING_LINE_RE.search(line) for line in lines):
        final_markers = ("final answer:", "answer:")
        for index, line in enumerate(lines):
            if line.lower().startswith(final_markers):
                return " ".join(lines[index:])

        non_reasoning = [line for line in lines if not REASONING_LINE_RE.search(line)]
        if non_reasoning:
            return non_reasoning[-1]

    return text.strip()
