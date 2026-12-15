//! Structural semantic segmenter.
//! Pure deterministic structural rules (no keyword matching, no ML).

use std::collections::BTreeMap;

use serde_json::{json, Value};

use super::{estimate_tokens, sha256_hex_str};

pub const TARGET_CHARS: usize = 520;
pub const MIN_CHARS: usize = 60;
pub const HARD_MAX_CHARS: usize = 900;
pub const CONTEXT_SNIPPET_CHARS: usize = 180;

#[derive(Clone, Debug)]
pub struct SegmentDraft {
    pub index: usize,
    pub content: String,
    pub original_content: String,
    pub heading_path: String,
    pub context: Value,
    pub content_hash: String,
    pub char_count: usize,
    pub token_count: i64,
}

impl SegmentDraft {
    pub fn context_json(&self) -> String {
        serde_json::to_string(&self.context).unwrap_or_else(|_| "{}".to_string())
    }
}

#[derive(Clone, Debug)]
struct Block {
    kind: &'static str,
    text: String,
    heading_path: String,
    heading_level: usize,
}

fn char_len(text: &str) -> usize {
    text.chars().count()
}

fn tail_chars(text: &str, limit: usize) -> String {
    let chars: Vec<char> = text.chars().collect();
    if chars.len() <= limit {
        return text.to_string();
    }
    chars[chars.len() - limit..].iter().collect()
}

fn head_chars(text: &str, limit: usize) -> String {
    text.chars().take(limit).collect()
}

fn normalise_text(text: &str) -> String {
    let replaced = text.replace("\r\n", "\n");
    let lines: Vec<String> = replaced
        .split('\n')
        .map(|line| line.trim_end().to_string())
        .collect();
    lines.join("\n").trim().to_string()
}

fn heading_match(line: &str) -> Option<(usize, String)> {
    // ^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$
    let chars: Vec<char> = line.chars().collect();
    let mut i = 0usize;
    while i < chars.len() && chars[i].is_whitespace() && i < 4 {
        i += 1;
    }
    if i > 3 {
        return None;
    }
    let hash_start = i;
    while i < chars.len() && chars[i] == '#' && i - hash_start < 6 {
        i += 1;
    }
    let level = i - hash_start;
    if level == 0 || level > 6 {
        return None;
    }
    if i >= chars.len() || !chars[i].is_whitespace() {
        return None;
    }
    // Consume required whitespace after hashes.
    while i < chars.len() && chars[i].is_whitespace() {
        i += 1;
    }
    if i >= chars.len() {
        return None;
    }
    let rest: String = chars[i..].iter().collect();
    let mut title = rest.trim_end().to_string();
    // Strip trailing '#' sequence and trailing whitespace (non-greedy group).
    loop {
        let trimmed = title.trim_end_matches('#').trim_end().to_string();
        if trimmed.len() == title.len() {
            break;
        }
        // Only strip if there was at least one trailing '#'; keep one content char.
        if trimmed.is_empty() {
            break;
        }
        title = trimmed;
        break;
    }
    if title.is_empty() {
        return None;
    }
    Some((level, title.trim().to_string()))
}

fn is_list_item(line: &str) -> bool {
    // ^\s*(?:[-*+]|\d+[.)、]|[（(]\d+[)）])\s+
    let trimmed = line.trim_start();
    if trimmed.is_empty() {
        return false;
    }
    let chars: Vec<char> = trimmed.chars().collect();
    let mut i = 0usize;
    let first = chars[0];
    if matches!(first, '-' | '*' | '+') {
        i = 1;
    } else if first.is_ascii_digit() {
        while i < chars.len() && chars[i].is_ascii_digit() {
            i += 1;
        }
        if i < chars.len() && matches!(chars[i], '.' | ')' | '、') {
            i += 1;
        } else {
            return false;
        }
    } else if matches!(first, '(' | '（') {
        i = 1;
        let digit_start = i;
        while i < chars.len() && chars[i].is_ascii_digit() {
            i += 1;
        }
        if i == digit_start {
            return false;
        }
        if i < chars.len() && matches!(chars[i], ')' | '）') {
            i += 1;
        } else {
            return false;
        }
    } else {
        return false;
    }
    i < chars.len() && chars[i].is_whitespace()
}

fn is_table_row(line: &str) -> bool {
    // ^\s*\|.*\|\s*$
    let trimmed = line.trim();
    trimmed.len() >= 2 && trimmed.starts_with('|') && trimmed.ends_with('|')
}

fn is_table_sep(line: &str) -> bool {
    // ^\s*\|?[\s:|-]+\|?\s*$
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return false;
    }
    trimmed
        .chars()
        .all(|c| c.is_whitespace() || matches!(c, ':' | '|' | '-'))
}

fn is_fence(line: &str) -> bool {
    let trimmed = line.trim_start();
    trimmed.starts_with("```") || trimmed.starts_with("~~~")
}

fn heading_stack_text(stack: &[(usize, String)]) -> String {
    stack
        .iter()
        .map(|(_, title)| title.as_str())
        .collect::<Vec<_>>()
        .join(" > ")
}

fn parse_blocks(text: &str) -> Vec<Block> {
    let normalised = normalise_text(text);
    if normalised.trim().is_empty() {
        return Vec::new();
    }
    let lines: Vec<&str> = normalised.split('\n').collect();
    let total = lines.len();
    let mut blocks: Vec<Block> = Vec::new();
    let mut stack: Vec<(usize, String)> = Vec::new();
    let mut index = 0usize;

    while index < total {
        let line = lines[index];
        let stripped = line.trim();
        if stripped.is_empty() {
            index += 1;
            continue;
        }
        if let Some((level, title)) = heading_match(line) {
            while let Some((top_level, _)) = stack.last() {
                if *top_level >= level {
                    stack.pop();
                } else {
                    break;
                }
            }
            stack.push((level, title));
            blocks.push(Block {
                kind: "heading",
                text: stripped.to_string(),
                heading_path: heading_stack_text(&stack),
                heading_level: level,
            });
            index += 1;
            continue;
        }
        if is_fence(line) || stripped.starts_with("$$") {
            let marker = if is_fence(line) {
                if stripped.starts_with("```") {
                    "```"
                } else {
                    "~~~"
                }
            } else {
                "$$"
            };
            let start = index;
            let closes_on_one_line = stripped.len() > 2 * marker.len()
                && stripped.starts_with(marker)
                && stripped.ends_with(marker);
            index += 1;
            if !closes_on_one_line {
                while index < total {
                    let candidate = lines[index].trim();
                    if marker == "$$" {
                        if candidate.ends_with("$$") && candidate != "$$" {
                            index += 1;
                            break;
                        }
                        if candidate == "$$" {
                            index += 1;
                            break;
                        }
                    } else if candidate.starts_with(marker) {
                        index += 1;
                        break;
                    }
                    index += 1;
                }
            }
            let block_text = lines[start..index].join("\n").trim().to_string();
            if !block_text.is_empty() {
                blocks.push(Block {
                    kind: "formula",
                    text: block_text,
                    heading_path: heading_stack_text(&stack),
                    heading_level: 0,
                });
            }
            continue;
        }
        if is_table_row(line)
            || (line.contains('|') && index + 1 < total && is_table_sep(lines[index + 1]))
        {
            let start = index;
            index += 1;
            while index < total {
                let candidate = lines[index];
                if candidate.trim().is_empty() {
                    break;
                }
                if is_table_row(candidate) || candidate.contains('|') {
                    index += 1;
                    continue;
                }
                break;
            }
            let table_text = lines[start..index].join("\n").trim().to_string();
            if !table_text.is_empty() {
                blocks.push(Block {
                    kind: "table",
                    text: table_text,
                    heading_path: heading_stack_text(&stack),
                    heading_level: 0,
                });
            }
            continue;
        }
        if is_list_item(line) {
            let start = index;
            index += 1;
            while index < total {
                let candidate = lines[index];
                if candidate.trim().is_empty() {
                    if index + 1 < total && is_list_item(lines[index + 1]) {
                        index += 1;
                        continue;
                    }
                    break;
                }
                if is_list_item(candidate) {
                    index += 1;
                    continue;
                }
                if candidate.starts_with(' ') || candidate.starts_with('\t') {
                    index += 1;
                    continue;
                }
                break;
            }
            let list_text = lines[start..index].join("\n").trim().to_string();
            if !list_text.is_empty() {
                blocks.push(Block {
                    kind: "list",
                    text: list_text,
                    heading_path: heading_stack_text(&stack),
                    heading_level: 0,
                });
            }
            continue;
        }
        // Paragraph until blank / heading / fence / formula / list / table row.
        let start = index;
        index += 1;
        while index < total {
            let candidate = lines[index];
            let stripped_candidate = candidate.trim();
            if stripped_candidate.is_empty() {
                break;
            }
            if heading_match(candidate).is_some() || is_fence(candidate) {
                break;
            }
            if stripped_candidate.starts_with("$$") || is_list_item(candidate) {
                break;
            }
            if is_table_row(candidate) {
                break;
            }
            index += 1;
        }
        let paragraph = lines[start..index].join("\n").trim().to_string();
        if !paragraph.is_empty() {
            blocks.push(Block {
                kind: "paragraph",
                text: paragraph,
                heading_path: heading_stack_text(&stack),
                heading_level: 0,
            });
        }
    }
    blocks
}

fn is_ascii_sentence(text: &str) -> bool {
    !text.chars().any(|c| {
        let cp = c as u32;
        (0x3400..=0x9fff).contains(&cp)
    })
}

fn split_sentences(text: &str) -> Vec<String> {
    let chars: Vec<char> = text.chars().collect();
    let mut parts: Vec<String> = Vec::new();
    let mut current = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        current.push(ch);
        let mut split_after = false;
        if matches!(ch, '。' | '！' | '？' | '!' | '?' | '；' | ';') {
            split_after = true;
        } else if ch == '.' {
            // (?<=\.)\s+(?=[A-Z0-9\u4e00-\u9fff])
            let mut j = i + 1;
            let mut has_ws = false;
            while j < chars.len() && chars[j].is_whitespace() {
                has_ws = true;
                j += 1;
            }
            if has_ws && j < chars.len() {
                let next = chars[j];
                let cp = next as u32;
                if next.is_ascii_uppercase()
                    || next.is_ascii_digit()
                    || (0x4e00..=0x9fff).contains(&cp)
                {
                    split_after = true;
                }
            }
        }
        if split_after {
            // Consume following whitespace as delimiter.
            let mut j = i + 1;
            while j < chars.len() && chars[j].is_whitespace() {
                j += 1;
            }
            let piece: String = current.trim().to_string();
            if !piece.is_empty() {
                parts.push(piece);
            }
            current.clear();
            i = j;
            continue;
        }
        i += 1;
    }
    let tail = current.trim().to_string();
    if !tail.is_empty() {
        parts.push(tail);
    }
    if parts.is_empty() {
        vec![text.to_string()]
    } else {
        parts
    }
}

fn split_table(block: &Block, target: usize) -> Vec<Block> {
    if (char_len(&block.text) as f64) <= (target as f64) * 1.5 {
        return vec![block.clone()];
    }
    let lines: Vec<&str> = block.text.split('\n').collect();
    let header_len = if lines.len() >= 2 && is_table_sep(lines[1]) {
        2
    } else {
        1
    };
    let header = &lines[..header_len.min(lines.len())];
    let body = &lines[header_len.min(lines.len())..];
    let header_chars: usize = header.iter().map(|l| char_len(l) + 1).sum();
    let mut pieces: Vec<Block> = Vec::new();
    let mut current: Vec<&str> = Vec::new();
    let mut current_len = header_chars;
    for row in body {
        let row_len = char_len(row) + 1;
        if !current.is_empty() && current_len + row_len > target {
            let mut combined: Vec<&str> = header.to_vec();
            combined.extend(current.iter().copied());
            pieces.push(Block {
                kind: "table",
                text: combined.join("\n").trim().to_string(),
                heading_path: block.heading_path.clone(),
                heading_level: 0,
            });
            current.clear();
            current_len = header_chars;
        }
        current.push(row);
        current_len += row_len;
    }
    if !current.is_empty() {
        let mut combined: Vec<&str> = header.to_vec();
        combined.extend(current.iter().copied());
        pieces.push(Block {
            kind: "table",
            text: combined.join("\n").trim().to_string(),
            heading_path: block.heading_path.clone(),
            heading_level: 0,
        });
    }
    if pieces.is_empty() {
        vec![block.clone()]
    } else {
        pieces
    }
}

fn split_list(block: &Block, target: usize) -> Vec<Block> {
    if (char_len(&block.text) as f64) <= (target as f64) * 1.5 {
        return vec![block.clone()];
    }
    let mut items: Vec<Vec<String>> = Vec::new();
    for line in block.text.split('\n') {
        if is_list_item(line) || items.is_empty() {
            items.push(vec![line.to_string()]);
        } else if let Some(last) = items.last_mut() {
            last.push(line.to_string());
        }
    }
    let mut pieces: Vec<Block> = Vec::new();
    let mut current: Vec<String> = Vec::new();
    let mut current_len = 0usize;
    for item in items {
        let item_len: usize = item.iter().map(|l| char_len(l) + 1).sum();
        if !current.is_empty() && current_len + item_len > target {
            pieces.push(Block {
                kind: "list",
                text: current.join("\n").trim().to_string(),
                heading_path: block.heading_path.clone(),
                heading_level: 0,
            });
            current.clear();
            current_len = 0;
        }
        current_len += item_len;
        current.extend(item);
    }
    if !current.is_empty() {
        pieces.push(Block {
            kind: "list",
            text: current.join("\n").trim().to_string(),
            heading_path: block.heading_path.clone(),
            heading_level: 0,
        });
    }
    if pieces.is_empty() {
        vec![block.clone()]
    } else {
        pieces
    }
}

fn join_sentences(sentences: &[String]) -> String {
    if sentences.iter().all(|s| is_ascii_sentence(s)) {
        sentences.join(" ").trim().to_string()
    } else {
        sentences.join("\n").trim().to_string()
    }
}

fn split_paragraph(block: &Block, target: usize) -> Vec<Block> {
    if char_len(&block.text) <= target {
        return vec![block.clone()];
    }
    let sentences = split_sentences(&block.text);
    if sentences.len() <= 1 {
        return vec![block.clone()];
    }
    let mut pieces: Vec<Block> = Vec::new();
    let mut current: Vec<String> = Vec::new();
    let mut current_len = 0usize;
    for sentence in sentences {
        let sentence_len = char_len(&sentence) + 1;
        if !current.is_empty() && current_len + sentence_len > target {
            pieces.push(Block {
                kind: "paragraph",
                text: join_sentences(&current),
                heading_path: block.heading_path.clone(),
                heading_level: 0,
            });
            current.clear();
            current_len = 0;
        }
        current_len += sentence_len;
        current.push(sentence);
    }
    if !current.is_empty() {
        pieces.push(Block {
            kind: "paragraph",
            text: join_sentences(&current),
            heading_path: block.heading_path.clone(),
            heading_level: 0,
        });
    }
    if pieces.is_empty() {
        vec![block.clone()]
    } else {
        pieces
    }
}

fn prepare_blocks(text: &str, target: usize) -> Vec<Block> {
    let mut prepared: Vec<Block> = Vec::new();
    for block in parse_blocks(text) {
        match block.kind {
            "table" => prepared.extend(split_table(&block, target)),
            "list" => prepared.extend(split_list(&block, target)),
            "paragraph" => prepared.extend(split_paragraph(&block, target)),
            _ => prepared.push(block),
        }
    }
    prepared
}

#[derive(Clone, Debug)]
struct PackedSegment {
    content: String,
    heading: String,
    kinds: Vec<String>,
    last_heading_line: String,
}

fn pack_segments(blocks: &[Block], target: usize) -> Vec<PackedSegment> {
    let mut segments: Vec<PackedSegment> = Vec::new();
    let mut current: Vec<Block> = Vec::new();
    let mut current_len = 0usize;
    let mut pending_heading: Vec<Block> = Vec::new();
    let mut last_heading_line = String::new();

    fn has_content(blocks: &[Block]) -> bool {
        blocks.iter().any(|b| b.kind != "heading")
    }

    let flush = |current: &mut Vec<Block>,
                 current_len: &mut usize,
                 last_heading_line: &str,
                 segments: &mut Vec<PackedSegment>| {
        let content_blocks: Vec<&Block> = current.iter().filter(|b| b.kind != "heading").collect();
        if content_blocks.is_empty() {
            return;
        }
        let content = current
            .iter()
            .map(|b| b.text.as_str())
            .collect::<Vec<_>>()
            .join("\n")
            .trim()
            .to_string();
        let heading = content_blocks
            .last()
            .map(|b| b.heading_path.clone())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| {
                current
                    .last()
                    .map(|b| b.heading_path.clone())
                    .unwrap_or_default()
            });
        let kinds = content_blocks
            .iter()
            .map(|b| b.kind.to_string())
            .collect::<Vec<_>>();
        if !content.is_empty() {
            segments.push(PackedSegment {
                content,
                heading,
                kinds,
                last_heading_line: last_heading_line.to_string(),
            });
        }
        current.clear();
        *current_len = 0;
    };

    for block in blocks {
        if block.kind == "heading" {
            if has_content(&current) {
                flush(
                    &mut current,
                    &mut current_len,
                    &last_heading_line,
                    &mut segments,
                );
            }
            pending_heading.push(block.clone());
            last_heading_line = block.text.clone();
            continue;
        }
        if !pending_heading.is_empty() {
            if has_content(&current) {
                flush(
                    &mut current,
                    &mut current_len,
                    &last_heading_line,
                    &mut segments,
                );
            }
            for heading_block in pending_heading.drain(..) {
                current_len += char_len(&heading_block.text) + 1;
                current.push(heading_block);
            }
        }
        let block_len = char_len(&block.text) + 1;
        if !current.is_empty() && current_len + block_len > target && has_content(&current) {
            let heading_blocks: Vec<Block> = current
                .iter()
                .filter(|b| b.kind == "heading")
                .cloned()
                .collect();
            flush(
                &mut current,
                &mut current_len,
                &last_heading_line,
                &mut segments,
            );
            if let Some(last) = heading_blocks.last() {
                current_len = char_len(&last.text) + 1;
                current = vec![last.clone()];
            }
        }
        current_len += block_len;
        current.push(block.clone());
    }
    if has_content(&current) {
        flush(
            &mut current,
            &mut current_len,
            &last_heading_line,
            &mut segments,
        );
    }
    segments
}

pub fn split_semantic_segments(content: &str, title: &str) -> Vec<SegmentDraft> {
    split_semantic_segments_with(content, title, TARGET_CHARS, MIN_CHARS, HARD_MAX_CHARS)
}

pub fn split_semantic_segments_with(
    content: &str,
    title: &str,
    target_chars: usize,
    min_chars: usize,
    max_chars: usize,
) -> Vec<SegmentDraft> {
    let raw = normalise_text(content);
    if raw.is_empty() {
        return Vec::new();
    }
    let target = target_chars.max(120);
    let blocks = prepare_blocks(&raw, target);
    let mut packed = pack_segments(&blocks, target);
    if packed.is_empty() {
        let first_line = raw
            .split('\n')
            .next()
            .map(|l| head_chars(l, 200))
            .unwrap_or_default();
        packed = vec![PackedSegment {
            content: raw.clone(),
            heading: title.to_string(),
            kinds: vec!["paragraph".to_string()],
            last_heading_line: first_line,
        }];
    }

    let mut merged: Vec<PackedSegment> = Vec::new();
    for item in packed {
        let can_merge = if let Some(prev) = merged.last() {
            prev.heading == item.heading
                && (char_len(&prev.content) < min_chars || char_len(&item.content) < min_chars)
                && char_len(&prev.content) + char_len(&item.content) + 1 <= max_chars
        } else {
            false
        };
        if can_merge {
            if let Some(prev) = merged.last_mut() {
                prev.content.push('\n');
                prev.content.push_str(&item.content);
                prev.kinds.extend(item.kinds);
            }
        } else {
            merged.push(item);
        }
    }

    let total = merged.len();
    let mut drafts: Vec<SegmentDraft> = Vec::with_capacity(total);
    for (index, item) in merged.iter().enumerate() {
        let before = if index > 0 {
            tail_chars(&merged[index - 1].content, CONTEXT_SNIPPET_CHARS)
        } else {
            String::new()
        };
        let after = if index + 1 < total {
            head_chars(&merged[index + 1].content, CONTEXT_SNIPPET_CHARS)
        } else {
            String::new()
        };
        let heading_path = if item.heading.is_empty() {
            title.to_string()
        } else {
            item.heading.clone()
        };
        let mut context_map: BTreeMap<String, Value> = BTreeMap::new();
        context_map.insert("after".to_string(), json!(after));
        context_map.insert("before".to_string(), json!(before));
        context_map.insert("block_types".to_string(), json!(item.kinds.clone()));
        context_map.insert("heading_path".to_string(), json!(heading_path));
        context_map.insert(
            "position".to_string(),
            json!(format!("{}/{}", index + 1, total)),
        );
        context_map.insert("segment_count".to_string(), json!(total));
        context_map.insert("segment_index".to_string(), json!(index));
        let context = serde_json::to_value(&context_map).unwrap_or_else(|_| json!({}));
        let content_hash = sha256_hex_str(&item.content);
        let char_count = char_len(&item.content);
        let token_count = estimate_tokens(&item.content);
        drafts.push(SegmentDraft {
            index,
            content: item.content.clone(),
            original_content: raw.clone(),
            heading_path,
            context,
            content_hash,
            char_count,
            token_count,
        });
    }
    drafts
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_text_single_segment() {
        let text = "机械臂由基座、连杆、关节和末端执行器组成。";
        let drafts = split_semantic_segments(text, "");
        assert_eq!(drafts.len(), 1);
        assert_eq!(drafts[0].content, text);
        assert_eq!(drafts[0].original_content, text);
        assert_eq!(drafts[0].context["position"], "1/1");
    }

    #[test]
    fn matches_segmenter_fixture() {
        let text = format!(
            "## 齿轮传动\n{}\n\n### 强度准则\n$$\\sigma_H = Z_E Z_H Z_\\varepsilon \\sqrt{{\\frac{{2KT_1}}{{bd_1^2}}}}$$\n式中 σ_H 为接触应力，K 为载荷系数。\n\n| 类型 | 失效形式 |\n|---|---|\n| 软齿面 | 点蚀 |\n| 硬齿面 | 折断 |\n\n- 第一条：轮齿折断\n- 第二条：齿面点蚀\n- 第三条：齿面磨损\n",
            "齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。".repeat(8)
        );
        let drafts = split_semantic_segments(&text, "齿轮传动");
        let expected: &[(usize, usize, i64, &str, &str)] = &[
            (
                0,
                296,
                269,
                "齿轮传动",
                "a426f2aea5fda10677288a808aa4a00a52d0f35e07a56b3cab321201932e45f3",
            ),
            (
                1,
                178,
                85,
                "齿轮传动 > 强度准则",
                "63fb5d6b6c39ab8673d1bd200325f15ab6524ff5627c8af8a4878794ef8208cf",
            ),
        ];
        assert_eq!(drafts.len(), expected.len());
        for (draft, (index, char_count, token_count, heading, hash)) in
            drafts.iter().zip(expected.iter())
        {
            assert_eq!(draft.index, *index);
            assert_eq!(draft.char_count, *char_count);
            assert_eq!(draft.token_count, *token_count);
            assert_eq!(&draft.heading_path, heading);
            assert_eq!(&draft.content_hash, hash);
            assert_eq!(draft.original_content, text.trim());
        }
    }

    #[test]
    fn keeps_blocks_and_context() {
        let text =
            "## 齿轮传动\n齿轮传动的失效形式包括轮齿折断、齿面点蚀、齿面磨损、齿面胶合和塑性变形。";
        let drafts = split_semantic_segments(text, "齿轮传动");
        assert!(!drafts.is_empty());
        assert!(drafts[0].heading_path.contains("齿轮传动"));
        assert_eq!(drafts[0].original_content, text.trim());
    }
}
