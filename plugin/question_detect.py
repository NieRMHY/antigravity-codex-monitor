"""Detect a decision at the end of a new, visible main-agent reply (never a transcript)."""
import re


_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_REPORTED = re.compile(
    r"(?:用户|你)(?:之前|此前|曾经)(?:问|说)(?:过)?|(?:(?:命令|终端|程序|日志)(?:的)?输出(?:如下)?|(?:以下是|下面是)?(?:引用|转述|摘录).*?|"
    r"比如|例如|举例(?:来说)?|示例|样例|command output|for example)\s*[:：]", re.I)
_OPTION = re.compile(r"^\s*(?:[-*+]\s+|(?:\d+|[A-Z])[.、)）：:]\s*)(\S.*)$")
_BINARY = re.compile(r"^(?P<intro>(?:接下来[，,]?|请问[，,]?|是否|[你您](?:想要?|希望|选择))*)\s*(?P<first>.+?)[，,]?\s*还是\s*(?P<second>.+?)[？?]$")
_ACTION = re.compile(r"^(?:保存|放弃|合并|继续|停止|终止|保留|允许|授权|拒绝|删除|取消|开始|执行|采用|选择|改用|用|先|直接|跳过|等待|检查|重试|暂停|恢复|切换)")
_DECISION = re.compile(r"是否|授权|同意|允许|选择|选哪|哪[个项种]|如何(?:处理|选择)|怎么(?:处理|选|做|办)|要不要|还是|"
                       r"\b(?:which|should I|would you|do you want)\b", re.I)


def detect_text_question(text):
    if not isinstance(text, str):
        return None
    tail = []
    fence = None
    reported = False
    example_started = False
    quoted = False
    for raw in text.splitlines():
        line = raw.strip()
        marker = _FENCE.match(line)
        if fence:
            if marker and line.rstrip(fence[0]) == "" and len(line) >= len(fence):
                fence = None
            continue
        if marker:
            tail.clear()
            fence = marker[1]
            continue
        if line.startswith(">"):
            quoted = True
            tail.clear()
            continue
        if quoted:
            if not line:
                quoted = False
            continue
        if context := _REPORTED.search(line):
            # A standalone lead-in can have a blank line before its example.
            inline = line[context.end():].lstrip(" \t:：")
            tail.clear()
            # A complete inline example ends on this line. A bare introduction
            # still owns the following example paragraph, even after a blank line.
            example_started = bool(inline)
            reported = not re.search(r"""[。！？.!?][”’」』"']*$""", inline)
            direct = re.search(r"(?<=[。！？.!?])\s*(?:现在|接下来)[，,]?\s*请(?:你|您)?(?:选择|决定|确认|问)", inline)
            if not direct:
                continue
            reported = False
            line = inline[direct.start():].strip()
        if reported:
            if not line and example_started:
                reported = False
                continue
            if not re.match(r"^(?:现在请你|现在请您|请你决定|请您决定)", line):
                example_started |= bool(line)
                continue
            reported = False
        if line.startswith("**") and line.endswith("**"):
            line = line[2:-2].strip()
        tail.append(line)
    while tail and not tail[-1]:
        tail.pop()
    if not tail or fence:
        return None
    options = []
    while tail and (match := _OPTION.fullmatch(tail[-1])):
        option = re.sub(r"\*\*(.+?)\*\*", r"\1", match[1])
        parts = re.split(r"\s+[—–-]\s+|：|:\s+", option, maxsplit=1)
        label = parts[0].strip().removeprefix("**").removesuffix("**")
        options.append({"label": label, "description": parts[1].strip() if len(parts) == 2 else ""})
        tail.pop()
        while tail and not tail[-1]:
            tail.pop()
    if not tail or not tail[-1].endswith(("?", "？")):
        return None
    # Keep the whole question, dropping preceding declarative sentences on the same line.
    lines = [tail.pop()]
    while tail and tail[-1] and not _OPTION.match(tail[-1]) and not re.search(r"[。！？.!?：:]$", tail[-1]):
        lines.append(tail.pop())
    paragraph = "\n".join(reversed(lines))
    question = re.split(r"(?<=[。！？!?])\s*|(?<=\.)\s+", paragraph[:-1])[-1].strip() + paragraph[-1]
    if len(options) >= 2 and _DECISION.search(question):
        options.reverse()
    elif not options and (match := _BINARY.fullmatch(question)):
        first, second = match["first"], match["second"]
        if "还是" in second:
            return None
        if not (_ACTION.match(first) or "你" in match["intro"] or "您" in match["intro"]):
            return None
        options = [{"label": choice.strip(" ，,"), "description": ""} for choice in (first, second)]
    else:
        return None
    if len({o["label"] for o in options}) < 2:
        return None
    return {"question": question, "options": options, "allow_free_text": True}
