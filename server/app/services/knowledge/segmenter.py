"""机理智枢：语义片段切分（Knowledge Engine 2.0，纯结构规则，不做关键词召回）。

切分目标：为语义片段级向量提供"可独立阅读、保留上下文"的知识依据片段，
而不是按固定字符数硬切。规则按优先级：

1. **标题层级**：Markdown 标题（``#``～``######``）开启新语义段，标题行随正文
   保留在片段内，同时记录 ``heading_path``；
2. **结构块不拆散**：围栏公式/代码块（``$$...$$``、````` ``` `````）、Markdown 表格、
   列表项各自作为原子块；长表格仅在行边界拆开并重复表头，列表只在条目边界拆开；
3. **自然段落与完整句子**：长段落只在句末标点（。！？；以及英文句号后空白）
   边界拆分，不切断公式、小数、编号；
4. **短块合并**：过短的相邻块在同一标题路径下合并，避免只含一行标题/序号的碎片；
5. **相邻上下文**：每个片段保存前后相邻片段摘要与标题路径，供检索后恢复上下文。

输出 :class:`SegmentDraft` 列表；片段内容、原始内容、顺序、上下文字段与哈希
由构图阶段一并保存到 ``mm_semantic_segment``。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

# 目标片段长度：约 300~600 字（中文约 300~500 token，不超过 Granite 512 token 太多）
TARGET_CHARS = 520
MIN_CHARS = 60
# 单个结构块（表格/公式）超过该长度时允许按行边界拆（表格重复表头）
HARD_MAX_CHARS = 900
CONTEXT_SNIPPET_CHARS = 180

_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)、]|[（(]\d+[)）])\s+")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+(?=[A-Z0-9\u4e00-\u9fff])")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass(slots=True)
class _Block:
    kind: str  # heading | paragraph | table | formula | list
    text: str
    heading_path: str
    heading_level: int = 0


@dataclass(slots=True)
class SegmentDraft:
    """一个待入库的语义片段。"""

    index: int
    content: str
    original_content: str
    heading_path: str = ""
    context: dict = field(default_factory=dict)
    content_hash: str = ""
    char_count: int = 0
    token_count: int = 0

    def context_json(self) -> str:
        return json.dumps(self.context, ensure_ascii=False, sort_keys=True)


def _estimate_tokens(text: str) -> int:
    """粗略 token 估算（中文按字符、其余按 4 字符 1 token），只用于展示。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff")
    return cjk + (len(text) - cjk + 3) // 4


def _normalise_text(text: str) -> str:
    lines = [line.rstrip() for line in (text or "").replace("\r\n", "\n").split("\n")]
    return "\n".join(lines).strip()


def _heading_stack_text(stack: list[tuple[int, str]]) -> str:
    return " > ".join(title for _, title in stack)


def _parse_blocks(text: str) -> list[_Block]:
    """把正文解析成结构块；标题保留为独立块并更新 heading_path。"""
    lines = _normalise_text(text).split("\n") if (text or "").strip() else []
    blocks: list[_Block] = []
    stack: list[tuple[int, str]] = []
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).strip()
            # 同级/更高级标题弹出栈；章节标题层级保持稳定
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            blocks.append(
                _Block(
                    kind="heading",
                    text=stripped,
                    heading_path=_heading_stack_text(stack),
                    heading_level=level,
                )
            )
            index += 1
            continue
        # 围栏公式/代码块：整块原子保留
        fence = _FENCE_RE.match(line)
        if fence or stripped.startswith("$$"):
            marker = fence.group(1) if fence else "$$"
            start = index
            # 单行闭合：``$$...$$`` 或单行围栏
            closes_on_one_line = (
                len(stripped) > 2 * len(marker)
                and stripped.startswith(marker)
                and stripped.endswith(marker)
            )
            index += 1
            if not closes_on_one_line:
                while index < total:
                    candidate = lines[index].strip()
                    if marker == "$$":
                        if candidate.endswith("$$") and candidate != "$$":
                            index += 1
                            break
                        if candidate == "$$":
                            index += 1
                            break
                    elif candidate.startswith(marker):
                        index += 1
                        break
                    index += 1
            block_text = "\n".join(lines[start:index]).strip()
            if block_text:
                blocks.append(
                    _Block(
                        kind="formula",
                        text=block_text,
                        heading_path=_heading_stack_text(stack),
                    )
                )
            continue
        # Markdown 表格：连续表格行
        if _TABLE_ROW_RE.match(line) or (
            "|" in line and index + 1 < total and _TABLE_SEP_RE.match(lines[index + 1])
        ):
            start = index
            index += 1
            while index < total:
                candidate = lines[index]
                if not candidate.strip():
                    break
                if _TABLE_ROW_RE.match(candidate) or "|" in candidate:
                    index += 1
                    continue
                break
            table_text = "\n".join(lines[start:index]).strip()
            if table_text:
                blocks.append(
                    _Block(
                        kind="table",
                        text=table_text,
                        heading_path=_heading_stack_text(stack),
                    )
                )
            continue
        # 列表：连续列表项（含缩进续行）视为一个列表块
        if _LIST_ITEM_RE.match(line):
            start = index
            index += 1
            while index < total:
                candidate = lines[index]
                if not candidate.strip():
                    # 空行后仍是列表项则继续（松散列表）
                    if index + 1 < total and _LIST_ITEM_RE.match(lines[index + 1]):
                        index += 1
                        continue
                    break
                if _LIST_ITEM_RE.match(candidate):
                    index += 1
                    continue
                if candidate.startswith((" ", "\t")):
                    index += 1
                    continue
                break
            list_text = "\n".join(lines[start:index]).strip()
            if list_text:
                blocks.append(
                    _Block(
                        kind="list",
                        text=list_text,
                        heading_path=_heading_stack_text(stack),
                    )
                )
            continue
        # 普通段落：直到空行、标题、表格、列表、围栏
        start = index
        index += 1
        while index < total:
            candidate = lines[index]
            stripped_candidate = candidate.strip()
            if not stripped_candidate:
                break
            if _HEADING_RE.match(candidate) or _FENCE_RE.match(candidate):
                break
            if stripped_candidate.startswith("$$") or _LIST_ITEM_RE.match(candidate):
                break
            if _TABLE_ROW_RE.match(candidate):
                break
            index += 1
        paragraph = "\n".join(lines[start:index]).strip()
        if paragraph:
            blocks.append(
                _Block(
                    kind="paragraph",
                    text=paragraph,
                    heading_path=_heading_stack_text(stack),
                )
            )
    return blocks


def _split_sentences(text: str) -> list[str]:
    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(text) if part and part.strip()]
    return parts or [text]


def _split_table(block: _Block, target: int) -> list[_Block]:
    """长表格按行边界拆开并重复表头；短表格保持完整。"""
    if len(block.text) <= target * 1.5:
        return [block]
    lines = block.text.split("\n")
    header = lines[:2] if len(lines) >= 2 and _TABLE_SEP_RE.match(lines[1]) else lines[:1]
    body = lines[len(header) :]
    pieces: list[_Block] = []
    current: list[str] = []
    current_len = sum(len(line) + 1 for line in header)
    for row in body:
        row_len = len(row) + 1
        if current and current_len + row_len > target and len(current) > 0:
            pieces.append(
                _Block(
                    kind="table",
                    text="\n".join(header + current).strip(),
                    heading_path=block.heading_path,
                )
            )
            current = []
            current_len = sum(len(line) + 1 for line in header)
        current.append(row)
        current_len += row_len
    if current:
        pieces.append(
            _Block(
                kind="table",
                text="\n".join(header + current).strip(),
                heading_path=block.heading_path,
            )
        )
    return pieces or [block]


def _split_list(block: _Block, target: int) -> list[_Block]:
    """列表项保持完整，只在条目边界分片。"""
    if len(block.text) <= target * 1.5:
        return [block]
    items: list[list[str]] = []
    for line in block.text.split("\n"):
        if _LIST_ITEM_RE.match(line) or not items:
            items.append([line])
        else:
            items[-1].append(line)
    pieces: list[_Block] = []
    current: list[str] = []
    current_len = 0
    for item in items:
        item_len = sum(len(line) + 1 for line in item)
        if current and current_len + item_len > target:
            pieces.append(
                _Block(
                    kind="list",
                    text="\n".join(current).strip(),
                    heading_path=block.heading_path,
                )
            )
            current = []
            current_len = 0
        current.extend(item)
        current_len += item_len
    if current:
        pieces.append(
            _Block(
                kind="list",
                text="\n".join(current).strip(),
                heading_path=block.heading_path,
            )
        )
    return pieces or [block]


def _split_paragraph(block: _Block, target: int) -> list[_Block]:
    """长段落按完整句子累积；超长单句保持原子（不切断公式/句子）。"""
    if len(block.text) <= target:
        return [block]
    sentences = _split_sentences(block.text)
    if len(sentences) <= 1:
        return [block]
    pieces: list[_Block] = []
    current: list[str] = []
    current_len = 0
    for sentence in sentences:
        sentence_len = len(sentence) + 1
        if current and current_len + sentence_len > target:
            pieces.append(
                _Block(
                    kind="paragraph",
                    text=" ".join(current).strip()
                    if all(_is_ascii_sentence(s) for s in current)
                    else "\n".join(current).strip(),
                    heading_path=block.heading_path,
                )
            )
            current = []
            current_len = 0
        current.append(sentence)
        current_len += sentence_len
    if current:
        pieces.append(
            _Block(
                kind="paragraph",
                text=" ".join(current).strip()
                if all(_is_ascii_sentence(s) for s in current)
                else "\n".join(current).strip(),
                heading_path=block.heading_path,
            )
        )
    return pieces or [block]


def _is_ascii_sentence(text: str) -> bool:
    return not any("\u3400" <= ch <= "\u9fff" for ch in text)


def _prepare_blocks(text: str, target: int) -> list[_Block]:
    prepared: list[_Block] = []
    for block in _parse_blocks(text):
        if block.kind == "table":
            prepared.extend(_split_table(block, target))
        elif block.kind == "list":
            prepared.extend(_split_list(block, target))
        elif block.kind == "paragraph":
            prepared.extend(_split_paragraph(block, target))
        else:
            prepared.append(block)
    return prepared


def _pack_segments(blocks: list[_Block], target: int) -> list[tuple[str, str, list[str], str]]:
    """把结构块打包为片段，返回 ``(content, heading_path, block_kinds, last_heading_line)``。"""
    segments: list[tuple[str, str, list[str], str]] = []
    current: list[_Block] = []
    current_len = 0
    pending_heading: list[_Block] = []
    last_heading_line = ""

    def flush() -> None:
        nonlocal current, current_len, last_heading_line
        content_blocks = [b for b in current if b.kind != "heading"]
        if not content_blocks:
            # 只有标题的片段：保留但不单独成段（除非整篇只有标题）
            return
        content = "\n".join(b.text for b in current).strip()
        heading = content_blocks[-1].heading_path or current[-1].heading_path
        kinds = [b.kind for b in content_blocks]
        if content:
            segments.append((content, heading, kinds, last_heading_line))
        current = []
        current_len = 0

    for block in blocks:
        if block.kind == "heading":
            if any(b.kind != "heading" for b in current):
                flush()
            pending_heading.append(block)
            last_heading_line = block.text
            continue
        # 新标题下的内容：把挂起的标题放进当前段
        if pending_heading:
            # 若当前段（理论上为空）已有内容则先收尾
            if any(b.kind != "heading" for b in current):
                flush()
            for heading_block in pending_heading:
                current.append(heading_block)
                current_len += len(heading_block.text) + 1
            pending_heading = []
        block_len = len(block.text) + 1
        if current and current_len + block_len > target and any(
            b.kind != "heading" for b in current
        ):
            # 保留最后一个标题行作为下一段上下文，避免后续段失去所属标题
            heading_blocks = [b for b in current if b.kind == "heading"]
            flush()
            if heading_blocks:
                current = [heading_blocks[-1]]
                current_len = len(heading_blocks[-1].text) + 1
        current.append(block)
        current_len += block_len
    if any(b.kind != "heading" for b in current):
        flush()
    return segments


def split_semantic_segments(
    content: str,
    *,
    title: str = "",
    target_chars: int = TARGET_CHARS,
    min_chars: int = MIN_CHARS,
    max_chars: int = HARD_MAX_CHARS,
) -> list[SegmentDraft]:
    """把一段规范知识内容切成有上下文关联的语义片段。

    返回至少一个片段（空正文返回空列表）。单片段内容与规范化后的原正文一致，
    便于索引构建时复用已编码的知识单元向量。
    """
    raw = _normalise_text(content)
    if not raw:
        return []
    blocks = _prepare_blocks(raw, max(120, int(target_chars)))
    packed = _pack_segments(blocks, max(120, int(target_chars)))
    if not packed:
        # 只有标题或无法识别块的退化文本：整段作为单一片段
        packed = [(raw, title, ["paragraph"], raw.splitlines()[0][:200] if raw else "")]

    # 同一标题路径下，过短片段与后继合并（不跨标题路径，不突破硬上限）
    merged: list[tuple[str, str, list[str], str]] = []
    for item in packed:
        content_text, heading, kinds, heading_line = item
        if (
            merged
            and merged[-1][1] == heading
            and (
                len(merged[-1][0]) < min_chars
                or len(content_text) < min_chars
            )
            and len(merged[-1][0]) + len(content_text) + 1 <= max_chars
        ):
            prev_content, prev_heading, prev_kinds, prev_heading_line = merged[-1]
            merged[-1] = (
                prev_content + "\n" + content_text,
                prev_heading,
                prev_kinds + kinds,
                prev_heading_line,
            )
        else:
            merged.append(item)

    drafts: list[SegmentDraft] = []
    total = len(merged)
    for index, (segment_text, heading, kinds, _heading_line) in enumerate(merged):
        before = merged[index - 1][0][-CONTEXT_SNIPPET_CHARS:] if index > 0 else ""
        after = (
            merged[index + 1][0][:CONTEXT_SNIPPET_CHARS] if index + 1 < total else ""
        )
        context = {
            "heading_path": heading or title,
            "before": before,
            "after": after,
            "block_types": kinds,
            "segment_index": index,
            "segment_count": total,
            "position": f"{index + 1}/{total}",
        }
        drafts.append(
            SegmentDraft(
                index=index,
                content=segment_text,
                original_content=raw,
                heading_path=heading or title,
                context=context,
                content_hash=hashlib.sha256(segment_text.encode("utf-8")).hexdigest(),
                char_count=len(segment_text),
                token_count=_estimate_tokens(segment_text),
            )
        )
    return drafts


__all__ = [
    "HARD_MAX_CHARS",
    "MIN_CHARS",
    "TARGET_CHARS",
    "SegmentDraft",
    "split_semantic_segments",
]
