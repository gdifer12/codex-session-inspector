"""Read-only, loopback-only inspector for one explicitly selected Codex rollout."""

import argparse
import hashlib
import json
import math
import mimetypes
import os
import re
import shlex
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from fork_history import inherit_history
from image_sources import IMAGE_KINDS, ImageSources
from input_sources import InputSources
from local_tokens import TOKENIZER, count_tokens
from source_files import SourceFiles, local_path, skill_path
from tool_definitions import definition_nodes, deferred_node, merge_nodes

try:
    import tomllib
except ImportError:  # Older Python can still inspect the rollout and follow the system appearance.
    tomllib = None


ASSETS = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/bridge.js": "bridge.js", "/styles.css": "styles.css",
          "/activity.js": "activity.js", "/activity.css": "activity.css"}
ASSET_ROOT = Path(__file__).resolve().parent
USAGE_FIELDS = {"input": "input_tokens", "cached": "cached_input_tokens", "output": "output_tokens"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
READERS = {"cat", "head", "tail", "sed"}
NAME = re.compile(r"[\w.:-]{1,100}\Z")
SKILL_PATH = re.compile(r"(?:[\w .+/@~-]+/)?SKILL\.md\Z")
PARTS = ("skills", "mcp", "tools", "messages", "other")
RESIDUAL_PARTS = ("reasoning", "images", "agents")
COMPOSITION_KINDS = (*PARTS, *RESIDUAL_PARTS, "unattributed")

# Desktop 26.1120.50957 preset colors when there is no explicit Chrome theme.
# Values are surface, ink, accent, diff added, diff removed and contrast.
PRESET_COLORS = {
    ("absolutely", "dark"): ("#2d2d2b", "#f9f9f7", "#cc7d5e", "#00c853", "#ff5f38", None),
    ("absolutely", "light"): ("#f9f9f7", "#2d2d2b", "#cc7d5e", "#00c853", "#ff5f38", None),
    ("ayu", "dark"): ("#10141c", "#bfbdb6", "#e6b450", "#70bf56", "#f26d78", None),
    ("catppuccin", "dark"): ("#1e1e2e", "#cdd6f4", "#cba6f7", "#a6e3a1", "#f38ba8", None),
    ("catppuccin", "light"): ("#eff1f5", "#4c4f69", "#8839ef", "#40a02b", "#d20f39", None),
    ("dracula", "dark"): ("#282a36", "#f8f8f2", "#ff79c6", "#50fa7b", "#ff5555", None),
    ("everforest", "dark"): ("#2d353b", "#d3c6aa", "#a7c080", "#a7c080", "#e67e80", None),
    ("everforest", "light"): ("#fdf6e3", "#5c6a72", "#93b259", "#8da101", "#f85552", None),
    ("github", "dark"): ("#0d1117", "#e6edf3", "#1f6feb", "#3fb950", "#f85149", None),
    ("github", "light"): ("#ffffff", "#1f2328", "#0969da", "#1a7f37", "#cf222e", None),
    ("gruvbox", "dark"): ("#282828", "#ebdbb2", "#458588", "#ebdbb2", "#cc241d", None),
    ("gruvbox", "light"): ("#fbf1c7", "#3c3836", "#458588", "#3c3836", "#cc241d", None),
    ("linear", "dark"): ("#0f0f11", "#e3e4e6", "#606acc", "#69c967", "#ff7e78", None),
    ("linear", "light"): ("#fcfcfd", "#1b1b1b", "#5e6ad2", "#52a450", "#c94446", None),
    ("lobster", "dark"): ("#111827", "#e4e4e7", "#ff5c5c", "#22c55e", "#ff5c5c", None),
    ("material", "dark"): ("#212121", "#eeffff", "#80cbc4", "#c3e88d", "#f07178", None),
    ("matrix", "dark"): ("#040805", "#b8ffca", "#1eff5a", "#1eff5a", None, None),
    ("monokai", "dark"): ("#272822", "#f8f8f2", "#99947c", "#86b42b", "#c4265e", None),
    ("night-owl", "dark"): ("#011627", "#d6deeb", "#44596b", "#c5e478", "#ef5350", None),
    ("nord", "dark"): ("#2e3440", "#d8dee9", "#88c0d0", "#a3be8c", "#bf616a", None),
    ("notion", "dark"): ("#191919", "#d9d9d8", "#3183d8", "#4ec9b0", None, None),
    ("notion", "light"): ("#ffffff", "#37352f", "#3183d8", "#008000", "#a31515", None),
    ("og", "dark"): ("#343541", "#d1d5db", "#10a37f", "#65c99a", "#f28b82", None),
    ("one", "dark"): ("#282c34", "#abb2bf", "#4d78cc", "#8cc265", "#e05561", None),
    ("one", "light"): ("#fafafa", "#383a42", "#526fff", "#3bba54", "#e45649", None),
    ("oscurange", "dark"): ("#0b0b0f", "#e6e6e6", "#f9b98c", None, None, None),
    ("proof", "light"): ("#f5f3ed", "#2f312d", "#3d755d", "#3d755d", None, None),
    ("raycast", "dark"): ("#101010", "#fefefe", "#ff6363", "#59d499", "#ff6363", None),
    ("raycast", "light"): ("#ffffff", "#030303", "#ff6363", "#006b4f", "#b12424", None),
    ("rose-pine", "dark"): ("#232136", "#e0def4", "#ea9a97", "#9ccfd8", "#908caa", None),
    ("rose-pine", "light"): ("#faf4ed", "#575279", "#d7827e", "#56949f", "#797593", None),
    ("sentry", "dark"): ("#2d2935", "#e6dff9", "#7055f6", "#8ee6d7", None, None),
    ("solarized", "dark"): ("#002b36", "#839496", "#d30102", "#859900", "#dc322f", None),
    ("solarized", "light"): ("#fdf6e3", "#657b83", "#b58900", "#859900", "#dc322f", None),
    ("temple", "dark"): ("#02120c", "#c7e6da", "#e4f222", None, None, None),
    ("tokyo-night", "dark"): ("#1a1b26", "#a9b1d6", "#3d59a1", "#449dab", "#914c54", None),
    ("vercel", "dark"): ("#000000", "#ededed", "#006efe", "#00AD3A", "#F13342", 50),
    ("vercel", "light"): ("#ffffff", "#171717", "#006aff", "#28A948", "#EB001D", 40),
    ("vscode-plus", "dark"): ("#1e1e1e", "#d4d4d4", "#007acc", "#369432", "#f44747", None),
    ("vscode-plus", "light"): ("#ffffff", "#000000", "#007acc", "#008000", "#ee0000", None),
    ("xcode", "dark"): ("#1f1f24", "#ffffff", "#5482ff", "#67b7a4", "#fc6a5d", None),
    ("xcode", "light"): ("#ffffff", "#000000", "#0e0eff", None, "#c41a16", None),
}



def text_blocks(content):
    """Only plaintext delivered to the model. In particular, never count image URLs or ciphertext."""
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [part["text"] for part in content if isinstance(part, dict)
            and part.get("type") in {"input_text", "output_text", "text"} and isinstance(part.get("text"), str)]


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def mcp_item(item):
    return any(isinstance(item.get(key), str) and item[key].startswith("mcp__") for key in ("name", "namespace"))


def input_kind(role, block, kind=None, provenance=None):
    if kind == "host_skills.instructions" or provenance == "skills":
        return "skills"
    if kind in ("tools.deferred_namespaces", "tools.incremental_update"):
        return "tools"
    if kind == "user.text":
        return "messages"
    if kind in ("agents_md.instructions", "model.base_instructions", "generic.developer_instructions",
                "permissions.instructions", "collaboration_mode.instructions", "environments.environment_context",
                "multi_agent.role_instructions", "multi_agent.mode_instructions", "plugins.recommendations",
                "additional_content.codex_apps_client_time_context") or provenance in ("agents_md", "developer_instructions"):
        return "other"
    if provenance == "user":
        return "messages"
    block = block.strip()
    if role in {"developer", "system"}:
        if block.startswith(("<skills_instructions>", "<skill>")) and block.endswith(("</skills_instructions>", "</skill>")):
            return "skills"
        if block.startswith("<tools>") and block.endswith("</tools>"):
            return "tools"
        return "other"
    if role == "user" and ((block.startswith("# AGENTS.md instructions for ") and block.endswith("</INSTRUCTIONS>"))
                           or (block.startswith("<environment_context>") and block.endswith("</environment_context>"))):
        return "other"
    return "messages"


def count_definitions(tools):
    count = 0
    for tool in tools if isinstance(tools, list) else ():
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "namespace":
            count += count_definitions(tool.get("tools"))
        elif isinstance(tool.get("type") or tool.get("name"), str):
            count += 1
    return count


def new_evidence():
    return {"toolDefinitions": 0, "imageBlocks": 0, "opaqueItems": 0}


def observe_item(evidence, item, image_sources, tool=None):
    tag = item.get("type")
    if tag == "additional_tools":
        evidence["toolDefinitions"] += count_definitions(item.get("tools"))
    content = item.get("output") if tag in ("function_call_output", "custom_tool_call_output") else item.get("content")
    blocks = content if isinstance(content, list) else ()
    block_types = [b.get("type") for b in blocks if isinstance(b, dict)]
    images = sum(kind in IMAGE_KINDS for kind in block_types)
    if images:
        image_sources.add(item, blocks, tool)
    evidence["imageBlocks"] += images
    opaque = "encrypted_content" in block_types
    if item.get("encrypted_content"):
        # A visible call can carry an encrypted copy of the same arguments. A separate
        # encrypted content block (also seen alongside an agent message) is its own evidence.
        has_args = tag in ("function_call", "custom_tool_call") and isinstance(
            item.get("arguments") if tag == "function_call" else item.get("input"), str)
        if not has_args and not images and not text_blocks(content):
            opaque = True
    if opaque:
        evidence["opaqueItems"] += 1
        if tag == "agent_message":
            evidence["opaqueAgentMessages"] = evidence.get("opaqueAgentMessages", 0) + 1


def encrypted_message(item, args):
    # A call can carry an encrypted copy alongside ordinary, visible arguments.
    # Only the protected collaboration message itself invalidates the text estimate.
    if (item.get("type") != "function_call" or item.get("namespace") not in (None, "collaboration")
            or item.get("name") not in ("spawn_agent", "followup_task", "send_message")):
        return False
    try:
        fields = json.loads(args) if isinstance(args, str) else args
    except (ValueError, RecursionError):
        return bool(item.get("encrypted_content"))
    message = fields.get("message") if isinstance(fields, dict) else None
    if not isinstance(message, str):
        return bool(item.get("encrypted_content"))
    return bool(re.fullmatch(r"gAAAA[A-Za-z0-9_+=/-]{75,}", message))


class ToolHistory:
    """Retained tool text. A new catalog is built only when definitions change."""

    def __init__(self):
        self.nodes = []
        self.calls = 0
        self.encrypted_estimates = 0
        self.encrypted_unknown = 0

    def define(self, sizes, nodes):
        if nodes:
            self.nodes = merge_nodes(self.nodes, nodes)
            sizes["tools"] += sum(node["tokens"] for node in nodes)

    def charge_call(self, sizes, item):
        args = item.get("arguments") if item["type"] == "function_call" else item.get("input")
        if encrypted_message(item, args):
            self.encrypted_unknown += 1
            return None, None, True
        if isinstance(args, (dict, list)):
            args = json_text(args)
        tokens = count_tokens(args) if isinstance(args, str) else None
        if tokens is not None:
            if mcp_item(item):
                sizes["mcp"] += tokens
            else:
                sizes["tools"] += tokens
                self.calls += tokens
        return args, tokens, False

    def freeze(self, catalogs, total):
        # Store one tree per revision rather than serializing it for every request and step.
        if not catalogs or catalogs[-1] is not self.nodes:
            catalogs.append(self.nodes)
        definitions = sum(node["tokens"] for node in self.nodes)
        return {"catalog": len(catalogs) - 1, "definitions": definitions, "calls": self.calls,
                "results": total - definitions - self.calls, "encryptedEstimates": self.encrypted_estimates,
                "encryptedUnknown": self.encrypted_unknown}


def add_item(sizes, item, evidence, tools, sources, image_sources):
    """Measure one retained response item, independently of repeated UI and token-count events."""
    if not isinstance(item, dict):
        return
    observe_item(evidence, item, image_sources)
    tag = item.get("type")
    if tag in {"message", "agent_message"}:
        content = item.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        meta = item.get("internal_chat_message_metadata_passthrough")
        meta = meta if isinstance(meta, dict) else {}
        kinds, metadata = meta.get("content_item_kinds"), meta.get("content_item_metadata")
        for i, block in enumerate(blocks):
            if not isinstance(block, dict) or block.get("type") not in ("input_text", "output_text", "text"):
                continue
            text = block.get("text")
            if not isinstance(text, str):
                continue
            kind = kinds[i] if isinstance(kinds, list) and i < len(kinds) else None
            source = metadata[i] if isinstance(metadata, list) and i < len(metadata) else None
            provenance = source.get("provenance") if isinstance(source, dict) else None
            category = input_kind(item.get("role"), text, kind, provenance.get("type") if isinstance(provenance, dict) else None)
            if category == "tools":
                tools.define(sizes, [deferred_node(text)])
            else:
                tokens = count_tokens(text)
                sizes[category] += tokens
                if category in ("skills", "other"):
                    sources.message(category, text, kind, source, tokens)
    elif tag == "additional_tools":
        tools.define(sizes, definition_nodes(item.get("tools")))
    elif tag in {"function_call", "custom_tool_call"}:
        tools.charge_call(sizes, item)
    elif tag in {"function_call_output", "custom_tool_call_output"}:
        sizes["mcp" if mcp_item(item) else "tools"] += sum(map(count_tokens, text_blocks(item.get("output"))))


class ResidualHistory:
    """Estimates within one retained context, advanced once per distinct measurement."""

    # Empirical median unexplained growth on ordinary transitions after accounting for reasoning.
    STEP_OVERHEAD = 22

    def __init__(self):
        self.reasoning = self.images = self.agents = 0
        self.previous = None
        self.mixed = 0

    def advance(self, residual, evidence, usage):
        images = evidence["imageBlocks"]
        agents = evidence.get("opaqueAgentMessages", 0)
        if self.previous is not None and residual >= 0:
            expected, old_images, old_agents = self.previous
            growth = max(0, residual - expected - self.STEP_OVERHEAD)
            if images > old_images and agents > old_agents:
                # This transition cannot be split from the log. Leave its growth in Unknown.
                self.mixed += 1
            elif images > old_images:
                self.images += growth
            elif agents > old_agents:
                self.agents += growth
        if self.mixed:
            evidence["mixedImageAgentSteps"] = self.mixed

        # Never borrow from visible text or restore clipped amounts at a later step.
        budget = max(0, residual)
        if self.reasoning + self.images + self.agents > budget:
            evidence["estimatesCapped"] = True
            self.reasoning = min(self.reasoning, budget)
            remaining = budget - self.reasoning
            if self.images + self.agents:
                self.images = self.images * remaining // (self.images + self.agents)
                self.agents = remaining - self.images
        parts = {"reasoning": self.reasoning, "images": self.images, "agents": self.agents}

        # This response's output can first appear in the NEXT input, including in a fork.
        reasoning = usage.get("reasoning_output_tokens")
        if type(reasoning) is not int or not 0 <= reasoning <= usage["output_tokens"]:
            reasoning = 0
        self.reasoning += reasoning
        self.previous = (residual + reasoning, images, agents) if residual >= 0 else None
        return parts


def composition(index, total, sizes, evidence=None, residual_parts=None):
    visible = sum(sizes.values())
    estimates = sizes.copy()
    details = {**evidence, "visibleEstimate": visible} if evidence is not None else None
    if visible > total:
        # The journal can exceed the input. Show its *relative* mix, keeping the original
        # estimates for inspection. Distribute rounding by largest remainder, in PARTS order.
        if details is not None:
            details["rawParts"] = [sizes[k] for k in PARTS]
        estimates = {k: n * total // visible for k, n in sizes.items()}
        order = sorted(PARTS, key=lambda k: sizes[k] * total % visible, reverse=True)
        for key in order[:total - sum(estimates.values())]:
            estimates[key] += 1
    if residual_parts:
        estimates.update(residual_parts)
    estimates["unattributed"] = total - sum(estimates.values())
    return {"request": index, "total": total,
            "parts": [{"kind": k, "tokens": estimates.get(k, 0)} for k in COMPOSITION_KINDS],
            "method": TOKENIZER, "estimated": True, "scope": "retained-plaintext", "evidence": details,
            "status": "scaled" if visible > total else "estimated"}


def name(value, fallback):
    return value if isinstance(value, str) and NAME.fullmatch(value) else fallback


def model_name(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w.:-][\w.:/@-]{0,127}", value) else None


def attributed_model(record):
    attribution = record.get("attribution")
    explicit = model_name(attribution.get("model")) if isinstance(attribution, dict) else None
    return explicit or model_name(record.get("server_model")) or model_name(record.get("model"))


def context_window(value):
    return value if type(value) is int and 0 < value <= 2**53 - 1 else None


BASE_CHROME = {
    "light": ("#ffffff", "#1a1c1f", "#339cff", "#00a240", "#ba2623", 45),
    "dark": ("#181818", "#ffffff", "#339cff", "#40c977", "#fa423e", 60),
}


def hex_color(value, fallback):
    return value.strip().lower() if isinstance(value, str) and re.fullmatch(r"#[\da-fA-F]{6}", value.strip(), re.ASCII) else fallback


def channels(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def mix_color(first, second, weight):
    weight = min(1, max(0, weight))
    return "#" + "".join(f"{math.floor(a + (b - a) * weight + .5):02x}" for a, b in zip(channels(first), channels(second)))


def alpha_color(color, opacity):
    # Native tokens round opacity to 3 places. Encode that number as a CSS hex alpha byte.
    opacity = float(f"{min(1, max(0, opacity)):.3f}")
    return color + f"{math.floor(opacity * 255 + .5):02x}"


def on_accent(color):
    red, green, blue = channels(color)
    values = (channel / 255 for channel in (red, green, blue))
    luminance = sum(weight * (n / 12.92 if n <= .04045 else ((n + .055) / 1.055) ** 2.4)
                    for n, weight in zip(values, (.2126, .7152, .0722)))
    if blue > red and blue > green:
        chroma = blue - min(red, green)
        hue = ((red - green) / chroma + 4) * 60
        saturation = chroma / blue
        if (saturation >= .8 and 205 <= hue <= 212) or (saturation >= .6 and 218 <= hue <= 233 and luminance <= .21):
            return "#ffffff"
    return "#000000" if luminance > .179 else "#ffffff"


def chrome_palette(desktop, variant):
    """Port of the desktop Chrome color generator. Return only normalized sRGB colors."""
    setting = "appearance" + variant.title()
    custom = desktop.get(setting + "ChromeTheme")
    default = BASE_CHROME[variant]
    preset = desktop.get(setting + "CodeThemeId")
    colors = PRESET_COLORS.get((preset, variant), default) if not isinstance(custom, dict) and isinstance(preset, str) else default
    custom = custom if isinstance(custom, dict) else {}
    semantic = custom.get("semanticColors")
    semantic = semantic if isinstance(semantic, dict) else {}
    surface, ink, accent = (hex_color(custom.get(k), colors[i]) for i, k in enumerate(("surface", "ink", "accent")))
    success = hex_color(semantic.get("diffAdded"), colors[3] or default[3])
    danger = hex_color(semantic.get("diffRemoved"), colors[4] or default[4])
    light = variant == "light"
    skill = hex_color(semantic.get("skill"), "#924ff7" if light else "#ad7bf9")
    raw_contrast = custom.get("contrast")
    contrast = colors[5] if colors[5] is not None else default[5]
    if type(raw_contrast) in (int, float) and 0 <= raw_contrast <= 100:
        contrast = math.floor(raw_contrast + .5)
    delta = contrast - default[5]
    strength = contrast / 100 + delta / 60 * .7
    if delta > 0:
        strength = default[5] / 100 + (strength - default[5] / 100) * 2
    white, black = "#ffffff", "#000000"
    under = mix_color(surface, ink if light else black, (.04 + delta * .0012) if light else (.16 + delta * .0015))
    panel = mix_color(surface, white if light else ink, (.18 + .008 * strength) if light else (.03 + .03 * strength))
    control = mix_color(surface, white if light else ink, (.09 + .04 * strength) if light else (.06 + .05 * strength))
    elevated = mix_color(surface, white if light else ink, (.16 + .12 * strength) if light else (.08 + .08 * strength))
    fonts = custom.get("fonts")
    custom_fonts = isinstance(fonts, dict) and any(fonts.get(k) for k in ("code", "ui", "content", "codeFace", "uiFace", "contentFace"))
    stock_dark = (not light and (surface, ink, accent, success, danger, contrast) == default
                  and not custom.get("opaqueWindows") and not custom_fonts)
    text = "#dfdfdf" if stock_dark else ink
    return {
        "surface": surface, "surfaceUnder": under, "panel": panel, "elevated": elevated, "control": control,
        "text": text, "secondaryText": alpha_color(ink, .65 + .1 * strength),
        "tertiaryText": alpha_color(ink, (.45 + .1 * strength) if light else (.42 + .13 * strength)),
        "border": alpha_color(ink, .06 + .04 * strength),
        "borderStrong": alpha_color(ink, (.09 if light else .12) + .06 * strength),
        "accent": accent, "accentText": accent if light else mix_color(accent, white, .3 + .15 * strength),
        "accentSoft": mix_color(surface if light else black, accent, (.11 + .04 * strength) if light else (.2 + .08 * strength)),
        "onAccent": on_accent(accent),
        "button": text, "buttonText": control, "buttonHover": "#303030" if light else "#ededed",
        "buttonSecondary": alpha_color(ink, .04 + .02 * strength),
        "buttonSecondaryHover": alpha_color(ink, (.04 if light else .06) + .03 * strength),
        "skill": skill, "success": success, "danger": danger,
    }


def desktop_appearance(path):
    desktop = {}
    if tomllib is not None:
        try:
            with path.open("rb") as stream:
                section = tomllib.load(stream).get("desktop")
            if isinstance(section, dict):
                desktop = section
        except (OSError, ValueError):
            pass
    mode = desktop.get("appearanceTheme")
    return (mode if mode in ("light", "dark") else "system",
            {variant: chrome_palette(desktop, variant) for variant in ("light", "dark")})


def counters(usage):
    if not isinstance(usage, dict):
        return None
    if not all(type(usage.get(key)) is int and usage[key] >= 0 for key in ("input_tokens", "output_tokens")):
        return None
    result = {key: usage.get(field, 0) for key, field in USAGE_FIELDS.items()}
    return result if all(type(number) is int and number >= 0 for number in result.values()) else None


def rollout(thread):
    sessions = Path.home() / ".codex" / "sessions"
    matches = list(sessions.glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    if len(matches) != 1:
        raise ValueError(f"Expected one rollout for this conversation, found {len(matches)}.")
    with matches[0].open("rb") as stream:
        first = json.loads(stream.readline())
    if first.get("type") != "session_meta" or first.get("payload", {}).get("id") != thread:
        raise ValueError("Rollout header does not match the requested conversation.")
    return matches[0]


def shell_words(line):
    lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|<>")
    lexer.whitespace_split = True
    return list(lexer)


def command_lines(argv):
    """Use only the outer script. Strings embedded in code or heredocs are not commands."""
    if not isinstance(argv, list) or not argv or not all(isinstance(word, str) for word in argv):
        return []
    prog = Path(argv[0]).name
    if prog not in SHELLS:
        return [argv]
    args = argv[1:]
    script = next((args[i + 1] for i, word in enumerate(args[:-1]) if word.startswith("-") and "c" in word), "")
    result = []
    for line in script.splitlines():
        # Do not parse a heredoc body, multiline quoted code, compound shell commands or substitution as evidence.
        if "<<" in line or "$(" in line or "`" in line:
            break
        try:
            words = shell_words(line)
        except ValueError:
            break
        if not words:
            continue
        if words[0] in {"if", "while", "for", "case", "function", "do", "then", "else", "{", "("}:
            break
        if words[0] in {"command", "exec"} and len(words) > 1 and not words[1].startswith("-"):
            words = words[1:]
        if not words:
            continue
        if Path(words[0]).name in SHELLS:
            result.extend(command_lines(words))
        else:
            result.append(words)
    return result


def factory(line, time, record):
    def event(kind, label, detail, **extra):
        return {"id": f"{line}-{kind}", "kind": kind, "name": label, "detail": detail, "time": time,
                "source": f"line {line} · {record}", "line": line, **extra}
    return event


PREVIEW_LIMIT = 160
TEXT_SECRET = re.compile(
    r"(?i)(?:\b(?:authorization|bearer|password|passwd|secret|credential|cookie|api[_ -]?key|access[_ -]?token)\b"
    r"|(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA)[\w-]{6,}|[A-Za-z0-9_+/=-]{28,}"
    r"|\b[A-Z_][A-Z_0-9]{2,}=|-----BEGIN|https?://[^\s/]*@|[\w.+-]+@[\w.-]+\.[a-z]{2,})")


def compact_previews(parts):
    text = " · ".join(dict.fromkeys(part for part in parts if part))
    return (text[:PREVIEW_LIMIT - 1].rstrip() + "…" if len(text) > PREVIEW_LIMIT else text) or None


def safe_filename(value):
    if not isinstance(value, str):
        return None
    base = Path(value).name
    if (re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}\.(?:py|[cm]?js|tsx?|html|css|md|png|jpe?g|svg|webp)", base, re.I)
            and not TEXT_SECRET.search(base) and not re.search(r"(?i)secret|credent|password|private[_-]?key|auth[_-]?token", base)):
        return base
    return None


def shell_preview(argv):
    """Project recognized command shapes. Never copy free-form operands, source code, environment or heredoc data."""
    if not isinstance(argv, list) or not argv or not all(isinstance(s, str) for s in argv):
        return None
    words = argv
    if Path(argv[0]).name in SHELLS:
        script = next((argv[i + 1] for i in range(1, len(argv) - 1)
                       if argv[i].startswith("-") and "c" in argv[i]), "")
        first = script.lstrip().partition("\n")[0][:2048]
        if matched := re.match(r"""cat\s*>\s*['"]?([\w./-]+)['"]?\s*<<""", first):
            output = safe_filename(matched[1])
            return f"cat > …/{output}" if output else None
        try:
            words = shell_words(first)
        except ValueError:
            return None
    if not words:
        return None
    command = Path(words[0]).name
    args = []
    for arg in words[1:]:
        if arg and all(c in ";&|<>" for c in arg):
            break
        args.append(arg)
    if command in ("python", "python3"):
        if args[:2] == ["-m", "unittest"] or args[:3] == ["-B", "-m", "unittest"]:
            head = args.index("unittest") + 1
            return " ".join([command, *args[:head], *(a for a in args[head:] if a in ("-v", "-q"))])
        filename = safe_filename(args[0]) if args else None
        return f"{command} …/{filename}" if filename else command
    if command == "node":
        check = args[:1] == ["--check"]
        filename = safe_filename(args[int(check)]) if len(args) > int(check) else None
        return "node" + (" --check" if check else "") + (f" …/{filename}" if filename else "")
    if command == "git":
        pos = 0
        while args[pos:pos + 1] in (["-c"], ["-C"]):
            pos += 2
        if pos < len(args) and args[pos] in ("diff", "status", "log", "show", "add", "commit"):
            return " ".join(["git", args[pos], *(a for a in args[pos + 1:] if a in ("--short", "--stat", "--cached"))])
        return "git"
    if command == "open" and args[:1] == ["-a"]:
        return "open -a ChatGPT.app" if len(args) > 1 and Path(args[1]).name == "ChatGPT.app" else "open -a …"
    if command in ("rg", "grep", "ls", "cat", "head", "tail", "sed"):
        return " ".join([command, *(a for a in args if a in ("-n", "-l", "-lt", "--files")), "…"])
    return None


def projected_call(label, args, custom=False):
    if custom:
        # A common code-mode wrapper starts with one literal shell invocation. Read that
        # argument as data. Template literals, dynamic expressions and arbitrary JS stay opaque.
        if label != "exec" or not isinstance(args, str):
            return None
        match = re.match(r"\s*text\(await\s+(?:Promise\.allSettled\(\[\s*)?tools\.exec_command\(\{\s*cmd\s*:\s*", args)
        if not match:
            return None
        try:
            cmd, end = json.JSONDecoder().raw_decode(args[:32768], match.end())
        except ValueError:
            return None
        if not isinstance(cmd, str) or args[end:].lstrip()[:1] not in (",", "}"):
            return None
        return shell_preview(["sh", "-c", cmd])
    if isinstance(args, str) and len(args) <= 32768:
        try:
            args = json.loads(args)
        except ValueError:
            return None
    if not isinstance(args, dict):
        return None
    if isinstance(label, str) and label.startswith("mcp__"):
        label = label.rsplit("__", 1)[-1]
    if label == "exec_command" and isinstance(args.get("cmd"), str):
        return shell_preview(["sh", "-c", args["cmd"]])
    if label in ("read_thread", "set_thread_title", "open_in_codex"):
        if label == "read_thread" and type(args.get("includeTurns")) is bool:
            return f"read_thread(includeTurns: {str(args['includeTurns']).lower()})"
        if label == "open_in_codex" and args.get("placement") in ("left", "right"):
            return f"open_in_codex(placement: {args['placement']})"
        return label + "(…)"
    return None


def projected_result(raw, code=None, depth=0):
    """Extract small, typed facts. Arbitrary stdout, JSON strings, paths and IDs never become previews."""
    if depth > 7:
        return None
    if isinstance(raw, list):
        return compact_previews(projected_result(part, depth=depth + 1) for part in raw[:8])
    if isinstance(raw, dict):
        if raw.get("type") in ("input_text", "output_text", "text"):
            return projected_result(raw.get("text"), depth=depth + 1)
        if raw.get("status") == "fulfilled" and "value" in raw:
            return projected_result(raw["value"], depth=depth + 1)
        if "output" in raw and ("exit_code" in raw or "session_id" in raw):
            summary = projected_result(raw["output"], raw.get("exit_code"), depth + 1)
            return summary or ("Process running" if type(raw.get("session_id")) is int else None)
        if raw.get("status") in ("queued", "completed", "failed"):
            return raw["status"].capitalize()
        if isinstance(raw.get("content"), list):
            return projected_result(raw["content"], depth=depth + 1)
        flags = []
        for key, value in raw.items():
            if (isinstance(key, str) and type(value) is bool and re.fullmatch(r"[a-z][A-Za-z_]{0,23}", key)
                    and not re.search(r"auth|token|key|credential|secret|password|passwd|cookie|session|bearer|env|email", key, re.I)):
                flags.append(f"{key}: {str(value).lower()}")
                if len(flags) == 3:
                    break
        return compact_previews(flags)
    if not isinstance(raw, str):
        return f"Exit {code}" if type(code) is int else None
    text = raw.strip()
    if text.startswith(("{", "[")) and len(text) <= 49152:
        try:
            summary = projected_result(json.loads(text), depth=depth + 1)
            if summary:
                return summary
        except (ValueError, RecursionError):
            pass
    if text.startswith("✓"):
        return "✓ …"
    match = re.search(r"(?m)^Ran (\d{1,7}) tests? in (\d{1,5}\.\d{1,6})s\s*\n\s*(OK|FAILED)\b", text[-8192:])
    if match:
        return f"Ran {match[1]} tests in {match[2]}s · {match[3]}"
    files = []
    for line in text[:8192].splitlines()[:50]:
        listing = re.fullmatch(r"[-dl][rwx@+sStT-]{9,12}\s+\d+\s+\S+\s+\S+\s+\d+\s+\w+\s+\d+\s+[\d:]+\s+([^/]+)", line)
        status = re.fullmatch(r"[ MARCD?!]{2} (\S+)", line)
        if (listing or status) and (filename := safe_filename((listing or status)[1])):
            files.append(filename)
            if len(files) == 2:
                break
    if files:
        return compact_previews(files)
    if type(code) is int:
        return f"Exit {code}" + (" · no stdout" if not text else "")
    return None


def reply_excerpt(item):
    if (item.get("phase") not in (None, "final_answer", "commentary")
            or item.get("channel") not in (None, "final", "commentary") or item.get("recipient") not in (None, "all")):
        return None
    for block in text_blocks(item.get("content")):
        line = block.strip().partition("\n")[0]
        line = re.sub(r"\[([^]\n]{1,120})\]\([^)]*\)", r"\1", line)
        if (not line or len(line) > 1024 or line.startswith(("<", "[", "#!")) or any(c in line for c in "{}`")
                or TEXT_SECRET.search(line) or re.match(r"(const|let|var|function|export|import|def|curl|sudo|ssh)\s", line)
                or re.search(r"(?i)(?:token|пароль|секрет|токен|passphrase)\s*(?:[:=]|—| is )", line)
                or any(ord(c) < 32 for c in line)):
            continue
        line = re.sub(r"(?:https?://|/Users/|/home/|/private/|/tmp/)[^\s]+", "…", line)
        return compact_previews([line])
    return None


def runtime_fields(item):
    result = {}
    if isinstance(item.get("status"), str):
        result["status"] = name(item["status"], "unknown")
    if type(item.get("exit_code")) is int:
        result["exitCode"] = item["exit_code"]
    duration = item.get("duration")
    if isinstance(duration, dict) and isinstance(duration.get("secs"), (int, float)):
        result["durationMs"] = round(duration["secs"] * 1000 + duration.get("nanos", 0) / 1e6)
    return result


def timestamp_ms(value):
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo is not None:
            return round(instant.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def tool_wall_ms(intervals):
    if any(start is None or end is None or end < start for start, end in intervals):
        return None
    total, previous_end = 0, None
    for start, end in sorted(intervals):
        if previous_end is not None:
            start = max(start, previous_end)
        if end >= start:
            total += end - start
            previous_end = end
    return total


def command_events(item, make):
    lines = command_lines(item.get("command"))
    executables = list(dict.fromkeys(name(Path(words[0]).name, "shell") for words in lines))
    fields = runtime_fields(item)
    code = fields.get("exitCode")
    text = "Local command" + (f" · exit code {code}" if code is not None else "")
    output = item.get("aggregated_output")
    if isinstance(output, str):
        fields["size"] = len(output)
    argv = item.get("command")
    if preview := shell_preview(["sh", "-c", argv] if isinstance(argv, str) else argv):
        fields["commandPreview"] = preview
    if preview := projected_result(output, code):
        fields["resultPreview"] = preview
    result = [make("command", " → ".join(executables[:4]) or "shell", text, **fields)]
    if code != 0 or fields.get("status") != "completed":
        return result
    skills = set()
    for words in lines:
        if Path(words[0]).name not in READERS:
            continue
        # Reading the start/end of a file is also observable. Do not treat other pipeline
        # stages, redirections, conditional commands or text arguments as file evidence.
        if "|" in words:
            pipe = words.index("|")
            tail = words[pipe + 1:]
            if not tail or Path(tail[0]).name not in {"head", "tail"} or any(
                not re.fullmatch(r"-[cn]?\d*|\d+", option) for option in tail[1:]
            ):
                continue
            words = words[:pipe]
        if any(set(token) <= set(";&|<>") for token in words[1:] if token):
            continue
        if words[0].endswith("sed") and any(token == "-i" or token.startswith("-i.") for token in words[1:]):
            continue
        for word in words[1:]:
            if not SKILL_PATH.fullmatch(word):
                continue
            path = Path(word)
            skill = path.parent.name
            if not skill and isinstance(item.get("cwd"), str):
                skill = Path(item["cwd"]).name
            if not skill or not NAME.fullmatch(skill) or skill in skills:
                continue
            # A multi-command shell reports the last command's status. Suppress reads with visible failure diagnostics.
            if isinstance(output, str) and any(word in msg for msg in output.splitlines()
                                                if msg.startswith(("cat:", "head:", "tail:", "sed:"))):
                continue
            skills.add(skill)
            read = make("skill", skill, f"{Path(words[0]).name} · {skill}/SKILL.md", status="completed")
            read["skillPath"] = skill_path(word, item.get("cwd"))
            read["id"] += f"-{len(skills)}"
            result.append(read)
    return result


def only_skill_read(item):
    argv = item.get("command")
    if not isinstance(argv, list) or not argv or not all(isinstance(s, str) for s in argv):
        return False
    if Path(argv[0]).name in SHELLS:
        if len(argv) != 3 or not argv[1].startswith("-") or "c" not in argv[1]:
            return False
        if len(argv[2].strip().splitlines()) != 1 or any(c in argv[2] for c in ("|", ";", "&", "<", ">", "`", "$(")):
            return False
    lines = command_lines(argv)
    if len(lines) != 1:
        return False
    reader, *args = lines[0]
    reader = Path(reader).name
    operands = [word for word in args if not re.fullmatch(r"--|-[\w]+", word)]
    if reader == "sed" and operands and re.fullmatch(r"[\d,$]+p", operands[0]):
        operands = operands[1:]
    if reader in {"head", "tail"} and operands and operands[0].isdigit():
        operands = operands[1:]
    return reader in READERS and bool(operands) and all(SKILL_PATH.fullmatch(path) for path in operands)


def collect_payload(item, events, call):
    """Keep transient matching evidence until the outer model-visible result arrives."""
    target = events[0]
    kind, fragments, argument = "tools", [], None
    if item.get("type") == "CommandExecution":
        argv = item.get("command")
        if isinstance(argv, list) and argv and all(isinstance(s, str) for s in argv):
            argument = (argv[-1] if len(argv) >= 3 and Path(argv[0]).name in SHELLS
                        and argv[-2].startswith("-") and "c" in argv[-2] else json_text(argv))
        if len(events) == 2 and events[1]["kind"] == "skill" and only_skill_read(item):
            target, kind = events[1], "skills"
        fragments = text_blocks(item.get("aggregated_output"))
    elif item.get("type") == "McpToolCall":
        kind = "mcp"
        if item.get("arguments") is not None:
            argument = json_text(item["arguments"])
        result = item.get("result")
        if isinstance(result, dict):
            fragments = text_blocks(result.get("content"))
    else:
        return
    target["payloadTokens"] = {"input": count_tokens(argument) if isinstance(argument, str) else None, "output": None}
    if call is not None:
        call["evidence"].append((kind, target, [s for s in fragments if 0 < len(s) <= 512_000]))


def split_result(sizes, blocks, call):
    """Charge nonoverlapping text ranges once, even when a JS wrapper returns several nested results."""
    base = "mcp" if call and call["mcp"] else "tools"
    remaining = list(map(count_tokens, blocks))
    total = sum(remaining)
    sizes[base] += total
    if not call or not call["evidence"]:
        return set(), total
    candidates = {}
    for kind, event, fragments in call["evidence"]:
        for raw in fragments:
            candidates.setdefault(raw, {})[event["id"]] = (kind, event)
    occupied = [[] for _ in blocks]
    credit = {}
    for raw, owners in sorted(candidates.items(), key=lambda pair: -len(pair[0])):
        if len(owners) != 1:
            continue
        kind, event = next(iter(owners.values()))
        found = False
        for version in dict.fromkeys((raw, json_text(raw)[1:-1])):
            for i, (block, ranges) in enumerate(zip(blocks, occupied)):
                if len(raw) < 48 and block != version:
                    continue
                start = block.find(version)
                end = start + len(version)
                if start < 0 or any(start < high and end > low for low, high in ranges):
                    continue
                ranges.append((start, end))
                # A BPE token can span two matched fragments. Never debit a
                # different block (or previous results) for a boundary token.
                n = remaining[i] if version == block else min(remaining[i], count_tokens(version))
                remaining[i] -= n
                sizes[base] -= n
                sizes[kind] += n
                credit[event["id"]] = credit.get(event["id"], 0) + n
                event["payloadTokens"]["output"] = credit[event["id"]]
                found = True
                break
            if found:
                break
    return set(credit), total


class CompactionLimits:
    """Incrementally read this thread's recorded thresholds from Codex's optional runtime log."""

    def __init__(self, path, thread):
        self.path, self.thread = path, thread
        self.signature = None
        self.cursor = 0
        self.entries = []
        self.revision = 0

    @staticmethod
    def entry(seconds, nanos, body):
        if not isinstance(body, str) or type(seconds) is not int or type(nanos) is not int or not 0 <= nanos < 10**9:
            return None
        prefix, marker, tail = body.rpartition("post sampling token usage ")
        if not marker or (prefix and not prefix.endswith(": ")):
            return None
        fields = dict(re.findall(r"(?:^|\s)(\w+)=([^\s]+)", tail))
        turn = fields.get("turn_id", "").strip('"')
        scope, limit = fields.get("auto_compact_limit_scope"), fields.get("auto_compact_scope_limit", "")
        try:
            if str(UUID(turn)) != turn.lower():
                return None
            stamp = datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{nanos:09d}Z"
        except (ValueError, OverflowError, OSError):
            return None
        positive = re.fullmatch(r"Some\(([1-9]\d{0,15})\)", limit)
        if scope not in ("Total", "BodyAfterPrefix") or (limit != "None" and not positive):
            return None
        tokens = int(positive[1]) if positive else None
        if tokens is not None and tokens > 2**53 - 1:
            return None
        window = re.fullmatch(r"Some\(([1-9]\d{0,15})\)", fields.get("full_context_window_limit", ""))
        window = int(window[1]) if window else None
        model = re.search(r'(?:^|[ {])model=("[^"]*"|[^\s}]+)', prefix)
        return {"turnId": turn.lower(), "time": stamp, "model": model_name(model[1].strip('"')) if model else None,
                "tokens": tokens if scope == "Total" else None,
                "window": window if window is not None and window <= 2**53 - 1 else None}

    def refresh(self):
        wal = self.path.with_name(self.path.name + "-wal")
        try:
            main = self.path.stat()
            try:
                journal = wal.stat()
            except FileNotFoundError:
                journal = None
            signature = (main.st_dev, main.st_ino, main.st_size, main.st_mtime_ns,
                         (journal.st_ino, journal.st_size, journal.st_mtime_ns) if journal else None)
            if signature == self.signature:
                return self.revision
            # With no WAL, an immutable read prevents creating sidecars for a checkpointed database.
            if journal and not self.path.with_name(self.path.name + "-shm").is_file():
                return self.revision
            uri = self.path.as_uri() + ("?mode=ro" if journal else "?mode=ro&immutable=1")
            with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                last, = db.execute("SELECT max(id) FROM logs WHERE thread_id=?", (self.thread,)).fetchone()
                last = last or 0
                cursor = self.cursor if self.signature and self.signature[:2] == signature[:2] and self.cursor <= last else 0
                samples = []
                if last > cursor:
                    rows = db.execute("""SELECT ts, ts_nanos, feedback_log_body FROM logs
                        WHERE thread_id=? AND id>? AND id<=? AND target='codex_core::session::turn'
                        AND instr(feedback_log_body, 'post sampling token usage ')>0 ORDER BY id""",
                                      (self.thread, cursor, last))
                    samples = [entry for row in rows if (entry := self.entry(*row)) is not None]
            self.cursor, self.signature = last, signature
        except (sqlite3.Error, OSError):
            return self.revision
        if samples:
            # Preserve previously observed history across log retention and database replacement.
            ordered = {(row["time"], row["turnId"]): row for row in (*self.entries, *samples)}
            entries, previous = [], {}
            for key in sorted(ordered):
                row = ordered[key]
                state = (row["tokens"], row["window"], row["model"])
                if previous.get(row["turnId"]) != state:
                    entries.append(row)
                    previous[row["turnId"]] = state
            if entries != self.entries:
                self.entries = entries
                self.revision += 1
        return self.revision


class Snapshot:
    def __init__(self, path, thread):
        self.path, self.thread = path, thread
        self.lock = threading.Lock()
        self.limits = CompactionLimits(path.parents[4] / "logs_2.sqlite", thread)
        self.reset()

    def reset(self):
        self.position = 0
        self.line = 0
        self.identity = None
        self.requests = []
        self.step_details = {}
        self.step_aliases = {}
        self.event_aliases = {}
        self.step_incoming = {}
        self.incoming_call_ids = []
        self.pending_user_message = False
        self.pending_reply_start = False
        self.step_event_locations = {}
        self.step_draft = None
        self.model_input_ms = None
        self.step_calls = {}
        self.compactor_index = None
        self.compaction_event_id = None
        self.pending = []
        self.frozen = None
        self.history_tokens = dict.fromkeys(PARTS, 0)
        self.history_evidence = new_evidence()
        self.residual_history = ResidualHistory()
        self.history_ids = set()
        self.history_tools = ToolHistory()
        self.sources = InputSources()
        self.image_sources = ImageSources(self.path)
        self.source_files = SourceFiles(self.path.parents[4])
        self.definition_catalogs = []
        self.frozen_tools = None
        self.frozen_tokens = None
        self.frozen_evidence = None
        self.composition = None
        self.last_authority = None
        self.explicit_compaction = False
        self.calls = {}
        self.seen_items = set()
        self.response_indices = {}
        self.cumulative = None
        self.last_compaction = None
        self.turn = None
        self.model = None
        self.turn_models = {}
        self.turn_windows = {}
        self.frozen_turn = None
        self.frozen_model = None
        self.history_revision = 0
        self.window = None
        self.updated = None
        self.totals = dict.fromkeys(USAGE_FIELDS, 0)
        self.title = "This conversation"
        self.index_signature = None

    def update_title(self):
        index = self.path.parents[4] / "session_index.jsonl"
        try:
            stat = index.stat()
            signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if self.index_signature == signature:
                return
            needle = f'"{self.thread}"'.encode()
            with index.open("rb") as stream:
                for line in stream:
                    if needle not in line or not line.endswith(b"\n"):
                        continue
                    try:
                        entry = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if entry.get("id") == self.thread and isinstance(entry.get("thread_name"), str):
                        self.title = entry["thread_name"][:300] or self.title
            self.index_signature = signature
        except OSError:
            pass

    def begin_response(self, start_step=True):
        # The model's first output closes its input. Tool execution may finish before the usage event is logged.
        if start_step and self.step_draft is None:
            self.step_draft = {"eventMap": self.step_incoming, "calls": [], "incomingCallIds": self.incoming_call_ids,
                               "userMessage": self.pending_user_message, "replyStart": self.pending_reply_start,
                               "modelStart": self.model_input_ms, "modelEnd": None, "toolIntervals": [],
                               "timing": {"modelMs": None, "toolsMs": 0}}
            self.model_input_ms = None
            self.pending_user_message = False
            self.pending_reply_start = False
            self.incoming_call_ids = []
            self.step_incoming = {}
        if self.frozen is None:
            self.frozen, self.pending = self.pending, []
            self.frozen_tokens = self.history_tokens.copy()
            self.frozen_evidence = self.history_evidence.copy()
            self.frozen_images = self.image_sources.freeze()
            self.frozen_tools = self.history_tools.freeze(self.definition_catalogs, self.frozen_tokens["tools"])
            # Source rows use copy-on-write. Assign delivery steps only after excluding mirrors and resets.
            self.frozen_source_rows = self.sources.rows
            self.frozen_turn = self.turn
            self.frozen_model = self.turn_models.get(self.turn)

    def step_event(self, destination, event, phase, call=None):
        ev = dict(event, phase=phase)
        if call is not None:
            public = call["public"]
            ev["callId"] = public["id"]
            if ev["id"] not in public["eventIds"]:
                public["eventIds"].append(ev["id"])
        key = ev["id"]
        previous = self.step_event_locations.get(key)
        if previous is not None and previous is not destination:
            previous.pop(key, None)
        destination[key] = ev
        self.step_event_locations[key] = destination
        self.history_revision += 1

    def incoming(self, event):
        self.model_input_ms = timestamp_ms(event["time"])
        self.pending.append(event)
        self.step_event(self.step_incoming, event, "input")

    def public_steps(self):
        steps = []
        for index, info in self.step_details.items():
            row = self.requests[index - 1]
            steps.append({**row, "endIndex": info["sourceIndices"][-1], "sourceIndices": info["sourceIndices"],
                          "delta": row["input"] - steps[-1]["input"] if steps else None,
                          "events": sorted(info["eventMap"].values(), key=lambda event: event["line"]),
                          "calls": info["calls"], "incomingCallIds": info["incomingCallIds"],
                          "userMessage": info["userMessage"], "replyStart": info["replyStart"],
                          **({"replyPreview": info["replyPreview"], "replyLine": info["replyLine"]}
                             if not info["calls"] and info.get("replyPreview") else {})})
        return steps

    def related_requests(self, index):
        first = self.requests[index - 1]
        for offset in range(first.get("duplicateOf", index) - 1, len(self.requests)):
            row = self.requests[offset]
            if row["usageKey"] != first["usageKey"]:
                break
            yield row

    def set_turn_model(self, turn, model):
        if self.turn_models.get(turn) not in (None, model):
            self.turn_windows.pop(turn, None)
        self.turn_models[turn] = model

    def set_response_evidence(self, index, model, window):
        for row in self.related_requests(index):
            if row.get("accountingReset"):
                continue
            if model and row["modelSource"] != "attribution":
                if row["windowSource"] == "turn" and row["model"] != model:
                    row.update(window=None, windowSource=None)
                row.update(model=model, modelSource="attribution")
                self.history_revision += 1
            if window and (row["window"] != window or row["windowSource"] != "usage"):
                row.update(window=window, windowSource="usage")
                self.history_revision += 1

    def estimate_encrypted_call(self, usage):
        # Usage describes the output of this step. Only add it to *future* input.
        draft = self.step_draft
        call = draft.pop("protectedCall", None)
        if not call or len(draft["calls"]) != 1 or draft.get("assistantText") or self.frozen_turn != self.turn:
            return
        reasoning = usage.get("reasoning_output_tokens")
        if type(reasoning) is not int or not 0 <= reasoning < usage["output_tokens"]:
            return
        tokens = usage["output_tokens"] - reasoning
        self.history_tokens["tools"] += tokens
        self.history_tools.calls += tokens
        self.history_tools.encrypted_unknown -= 1
        self.history_tools.encrypted_estimates += 1
        call["argumentTokens"] = call["public"]["argumentTokens"] = tokens
        # Some runtimes deliver the result before the usage record.
        if "resultPayload" in call:
            call["resultPayload"]["input"] = tokens

    def store_usage(self, usage, total, time, response_id=None, ledger=False, model=None, window=None):
        values = counters(usage)
        overall = counters(total)
        if values is None:
            return
        if window and self.turn_windows.get(self.turn) not in (None, window):
            # The turn-start limit no longer describes every measurement in this turn.
            self.turn_windows.pop(self.turn, None)
        if response_id and response_id in self.response_indices:
            self.set_response_evidence(self.response_indices[response_id], model, window)
            return
        if overall is not None and overall == self.cumulative:
            if self.requests and all(self.requests[-1].get(k) == v for k, v in values.items()):
                index = self.requests[-1]["index"]
                if response_id:
                    self.response_indices[response_id] = index
                same_measurement = self.frozen is None and self.requests[-1]["turnId"] == self.turn
                self.set_response_evidence(index, model, window if same_measurement else None)
            return
        previous_row = self.requests[-1] if self.requests else {}
        previous = previous_row.get("input")
        index = len(self.requests) + 1
        # Recent rollouts carry two accounting series. After compaction their cumulative
        # totals can differ even for the same response. Preserve every historical URL index.
        duplicate = (not ledger and self.frozen is None and self.last_authority == previous_row.get("index")
                     and self.turn == previous_row.get("turnId") and all(previous_row.get(k) == v for k, v in values.items()))
        reset = (not ledger and self.last_compaction == len(self.requests) and not any(values.values())
                 and overall is not None and self.cumulative is not None and overall["input"] < self.cumulative["input"])
        self.begin_response(start_step=not (duplicate or reset))
        if response_id:
            self.response_indices[response_id] = index
        fields = {"usageKey": previous_row["usageKey"], "duplicateOf": previous_row["index"]} if duplicate else {
            "usageKey": f"request-{index}"}
        if reset:
            fields["accountingReset"] = True
            parts, status, model, source = [0] * len(COMPOSITION_KINDS), "accounting-reset", None, None
            window, window_source = None, None
        elif duplicate:
            self.set_response_evidence(previous_row["index"], model, window)
            self.composition = {**self.composition, "request": index}
            parts, status = previous_row["inputParts"], previous_row["compositionStatus"]
            model, source = previous_row["model"], previous_row["modelSource"]
            window, window_source = previous_row["window"], previous_row["windowSource"]
        else:
            self.estimate_encrypted_call(usage)
            residual = values["input"] - sum(self.frozen_tokens.values())
            extra = self.residual_history.advance(residual, self.frozen_evidence, usage)
            self.composition = composition(index, values["input"], self.frozen_tokens, self.frozen_evidence, extra)
            if any(extra.values()):
                self.composition["scope"] = "retained-text-and-residual-estimates"
            elif self.frozen_tools["encryptedEstimates"]:
                self.composition["scope"] = "retained-text-and-call-estimates"
            parts = [part["tokens"] for part in self.composition["parts"]]
            status = self.composition["status"]
            turn_model = self.frozen_model if self.turn == self.frozen_turn else self.turn_models.get(self.turn)
            source = "attribution" if model else "turn" if turn_model else None
            model = model or turn_model
            window_source = "usage" if window else None
            if not window and model == self.turn_models.get(self.turn):
                window = self.turn_windows.get(self.turn)
                window_source = "turn" if window else None
            self.explicit_compaction = False
        breakdown = previous_row["toolsBreakdown"] if duplicate else self.frozen_tools
        source_index = previous_row["sourceIndex"] if duplicate else None
        if not (duplicate or reset):
            self.image_sources.publish(index, self.frozen_images)
            source_index = self.source_files.freeze(self.frozen_source_rows, index, self.sources.global_texts)
        timing = None
        if duplicate:
            timing = previous_row["timing"]
        elif not reset:
            draft = self.step_draft
            timing = draft["timing"]
            start, end = draft["modelStart"], draft["modelEnd"]
            if self.turn == self.frozen_turn and end is not None:
                if start is not None and end >= start:
                    timing["modelMs"] = end - start
                if self.model_input_ms is not None:
                    # The next input may arrive while this response is still streaming.
                    self.model_input_ms = max(self.model_input_ms, end)
        self.requests.append({"index": index, "time": time, **values, **fields, "model": model, "modelSource": source,
                              "timing": timing,
                              "toolsBreakdown": None if reset else breakdown,
                              "sourceIndex": source_index,
                              "window": window, "windowSource": window_source, "inputParts": parts, "compositionStatus": status,
                              "compositionEvidence": None if reset else self.composition["evidence"],
                              "delta": values["input"] - previous if previous is not None else None,
                              "turnId": self.turn, "events": self.frozen})
        if duplicate:
            canonical = previous_row["index"]
            self.step_details[canonical]["sourceIndices"].append(index)
            self.step_aliases[index] = canonical
        elif reset:
            if self.step_details:
                self.step_aliases[index] = self.compactor_index or next(reversed(self.step_details))
        else:
            self.step_draft["sourceIndices"] = [index]
            self.step_details[index] = self.step_draft
            self.step_aliases[index] = index
            self.step_draft = None
        if ledger:
            self.last_authority = index
        self.frozen = None
        self.frozen_tokens = None
        self.frozen_evidence = None
        self.frozen_tools = None
        self.cumulative = overall
        if not (duplicate or reset):
            self.totals = overall or {key: self.totals[key] + values[key] for key in USAGE_FIELDS}
        self.updated = time

    def nested(self, item, time, source=None):
        kind = item.get("type")
        identity = (kind, item.get("id"), item.get("kind"))
        if item.get("id"):
            if identity in self.seen_items:
                return
            self.seen_items.add(identity)
        if kind == "UserMessage":
            # The transcript also uses role=user for AGENTS.md and environment updates.
            self.pending_user_message = True
            self.model_input_ms = timestamp_ms(time)
            return
        make = factory(self.line, time, source or f"item_completed.{kind}")
        fields = runtime_fields(item)
        if kind == "CommandExecution":
            events = command_events(item, make)
        elif kind == "McpToolCall":
            label = f"{name(item.get('server'), 'mcp')}.{name(item.get('tool'), 'tool')}"
            if preview := projected_call(item.get("tool"), item.get("arguments")):
                fields["commandPreview"] = preview
            if preview := projected_result(item.get("result")):
                fields["resultPreview"] = preview
            events = [make("mcp", label, "MCP tool call", **fields)]
        elif kind == "SubAgentActivity":
            events = [make("agent", name(item.get("kind"), "subagent"), "Subagent activity", **fields)]
        elif kind == "Extension":
            events = [make("tool", name(item.get("kind"), "extension"), "Extension call", **fields)]
        elif kind == "ImageView":
            events = [make("tool", "view_image", "Image opened", **fields)]
        elif kind in {"ContextCompaction", "ContextCompacted"}:
            self.compaction(time, f"item_completed.{kind}")
            return
        else:
            return
        confirmed = next((self.step_calls[key] for key in
                          (item.get("parent_call_id"), item.get("call_id"), item.get("id"))
                          if isinstance(key, str) and key in self.step_calls), None)
        call = confirmed or self.calls.get(item.get("id"))
        if call is None and len(self.calls) == 1:
            candidate = next(iter(self.calls.values()))
            if candidate["name"] in {"exec", "wait", "exec_command", "write_stdin"}:
                call = candidate
        collect_payload(item, events, call if call and call["public"]["resultLine"] is None else None)
        if confirmed is not None:
            for event in events:
                self.step_event(confirmed["owner"]["eventMap"], event, "tool", confirmed)
        else:
            for event in events:
                self.step_event(self.step_incoming, event, "observed")
            if call is not None:
                call["candidates"].append(events)
        if call is not None and call["public"]["resultLine"] is None:
            call["events"].extend(events)
        else:
            # Independent activity has timing evidence only; no model-visible output is implied.
            for event in events:
                if event["kind"] == "skill":
                    self.sources.read(event["skillPath"], None)
            self.pending.extend(events)

    def legacy_runtime(self, payload, time):
        # Older rollouts emit an execution notification in addition to or instead of
        # item_completed. A runtime completion alone does not establish a model-visible result.
        tag = payload["type"]
        if tag == "exec_command_end":
            item = {**payload, "type": "CommandExecution", "status": "completed" if payload.get("exit_code") == 0 else "failed"}
        else:
            invocation = payload.get("invocation")
            invocation = invocation if isinstance(invocation, dict) else {}
            item = {**invocation, "type": "McpToolCall", "result": payload.get("result")}
        item["id"] = item["call_id"] = payload.get("call_id")
        self.nested(item, time, f"event_msg.{tag}")

    def compaction(self, time, source, replacement=None, response_id=None):
        explicit_index = self.response_indices.get(response_id) if isinstance(response_id, str) else None
        if source == "compacted":
            self.compactor_index = self.step_aliases.get(explicit_index)
        elif not self.explicit_compaction and self.last_compaction != len(self.requests):
            self.compactor_index = None
        repeated_notice = self.explicit_compaction and source != "compacted"
        if explicit_index:
            # The compactor sends its own prompt. Its measured input is valid, but the
            # ordinary conversation's role split and selected chat model do not identify it.
            if owner := self.step_details.get(self.compactor_index):
                # The compactor's input is separate from the ordinary turn's last input.
                owner["timing"]["modelMs"] = None
                owner["incomingCallIds"] = []
                owner.pop("replyPreview", None)
            for row in self.related_requests(self.response_indices[response_id]):
                if row["compositionStatus"] == "compaction-input-unknown":
                    continue
                row["inputParts"] = [0] * (len(COMPOSITION_KINDS) - 1) + [row["input"]]
                row["compositionStatus"] = "compaction-input-unknown"
                row["compositionEvidence"] = None
                row["toolsBreakdown"] = None
                row["sourceIndex"] = None
                self.image_sources.forget(row["index"])
                if row["modelSource"] != "attribution":
                    row.update(model=None, modelSource=None)
                if row["windowSource"] == "turn":
                    row.update(window=None, windowSource=None)
                if self.composition and self.composition["request"] == row["index"]:
                    self.composition = composition(row["index"], row["input"], dict.fromkeys(PARTS, 0))
                    self.composition["status"] = row["compositionStatus"]
                self.history_revision += 1
        # A detailed compacted record can follow an earlier notification for the same reset.
        detailed = source == "compacted"
        if detailed or (not self.explicit_compaction and self.last_compaction != len(self.requests)):
            self.model_input_ms = timestamp_ms(time)
            self.incoming_call_ids = []
            if self.step_draft:
                self.step_draft["incomingCallIds"] = []
            self.history_tokens = dict.fromkeys(PARTS, 0)
            self.history_evidence = new_evidence()
            self.residual_history = ResidualHistory()
            self.history_ids.clear()
            self.history_tools = ToolHistory()
            self.sources.clear()
            self.image_sources.pending = []
            if self.step_draft:
                self.step_draft.pop("protectedCall", None)
            for item in replacement if isinstance(replacement, list) else ():
                if isinstance(item, dict) and self.new_history_item(item):
                    add_item(self.history_tokens, item, self.history_evidence, self.history_tools,
                             self.sources, self.image_sources)
        if detailed:
            self.explicit_compaction = True
        if self.last_compaction == len(self.requests):
            if explicit_index and self.compaction_event_id:
                marker = self.step_event_locations[self.compaction_event_id][self.compaction_event_id]
                self.step_event(self.step_details[self.compactor_index]["eventMap"], marker, "observed")
            return
        self.last_compaction = len(self.requests)
        event = factory(self.line, time, source)("compaction", "Context compaction", "Conversation history compacted")
        self.pending.append(event)
        if repeated_notice and self.compaction_event_id:
            self.event_aliases[event["id"]] = self.compaction_event_id
        else:
            self.compaction_event_id = event["id"]
            owner = self.step_details.get(self.compactor_index) if explicit_index else None
            self.step_event(owner["eventMap"] if owner else self.step_incoming, event, "observed")

    def new_history_item(self, item):
        identity = item.get("id") or item.get("call_id")
        if not isinstance(identity, str) or not identity:
            return True
        key = (item.get("type"), identity)
        if key in self.history_ids:
            return False
        self.history_ids.add(key)
        return True

    def start_call(self, item, time):
        key = item.get("call_id") or item.get("id")
        index = self.response_indices.get(item.get("response_id"))
        owner = self.step_details.get(self.step_aliases.get(index))
        self.begin_response(start_step=owner is None)
        owner = owner or self.step_draft
        start = timestamp_ms(time)
        interval = [start, None]
        owner["toolIntervals"].append(interval)
        owner["timing"]["toolsMs"] = None
        if owner is self.step_draft:
            owner["modelEnd"] = start
        observe_item(self.history_evidence, item, self.image_sources)
        args, tokens, protected = self.history_tools.charge_call(self.history_tokens, item)
        label = name(item.get("name"), "tool")
        namespace = name(item.get("namespace"), "")
        public = {"id": f"call-{self.line}", "name": f"{namespace}.{label}" if namespace else label,
                  "line": self.line, "argumentTokens": tokens, "outputTokens": None,
                  "resultLine": None, "eventIds": [], "status": "pending", "hasNonTextResult": False}
        if preview := projected_call(label, args, custom=item["type"] == "custom_tool_call"):
            public["commandPreview"] = preview
        call = {"name": label, "mcp": mcp_item(item), "events": [], "evidence": [], "candidates": [],
                "argumentTokens": tokens, "owner": owner, "public": public, "interval": interval}
        owner["calls"].append(public)
        if protected and owner is self.step_draft:
            owner["protectedCall"] = call
        if isinstance(key, str):
            self.calls[key] = call
            for identifier in (key, item.get("id")):
                if isinstance(identifier, str):
                    self.step_calls[identifier] = call
        self.history_revision += 1

    def result(self, item, time):
        key = item.get("call_id") or item.get("parent_call_id") or item.get("id")
        key = key if isinstance(key, str) else None
        call = self.step_calls.get(key)
        if call and call["public"]["resultLine"] is not None:
            return
        self.model_input_ms = timestamp_ms(time)
        if key in self.calls:
            self.calls.pop(key)
        elif call:
            for alias, candidate in list(self.calls.items()):
                if candidate is call:
                    del self.calls[alias]
        output = item.get("output")
        observe_item(self.history_evidence, item, self.image_sources, call["public"]["name"] if call else None)
        blocks = text_blocks(output)
        matched, tokens = split_result(self.history_tokens, blocks, call)
        if call:
            for event in call["events"]:
                if event["kind"] == "skill":
                    self.sources.read(event["skillPath"], event.get("payloadTokens", {}).get("output"))
        make = factory(self.line, time, "response_item." + item["type"])
        if not blocks and output != []:
            tokens = None
        summary = compact_previews(projected_result(block) for block in blocks[:8])
        if output == [] or output == "":
            summary = "Empty result"
        if not call:
            # A retained or older rollout can contain a result without its invocation.
            # It is observable as input to the next step. Its issuing response is unknown.
            event = make("mcp" if mcp_item(item) else "tool", name(item.get("name"), "Tool result"),
                         "Result received from an unrecorded invocation", visibleLine=self.line,
                         payloadTokens={"input": None, "output": tokens})
            if summary:
                event["resultPreview"] = summary
            self.step_event(self.step_incoming, event, "input")
            return
        public = call["public"]
        call["interval"][1] = self.model_input_ms
        owner = call["owner"]
        owner["timing"]["toolsMs"] = tool_wall_ms(owner["toolIntervals"])
        self.incoming_call_ids.append(public["id"])
        if summary:
            public["resultPreview"] = summary
        public.update(status="returned", resultLine=self.line, outputTokens=tokens,
                      hasNonTextResult=isinstance(output, list) and len(blocks) < len(output))
        for group in call["candidates"]:
            if any(event["id"] in matched for event in group):
                for event in group:
                    self.step_event(call["owner"]["eventMap"], event, "tool", call)
        event_map = call["owner"]["eventMap"]
        commands = [public.get("commandPreview"), *(event_map[e].get("commandPreview") for e in public["eventIds"] if e in event_map)]
        if commands := compact_previews(commands):
            public["commandPreview"] = commands
        call["evidence"].clear()
        call["candidates"].clear()
        self.history_revision += 1
        events = call["events"]
        if not events or not public["eventIds"]:
            label = call["name"]
            kind = ("mcp" if call["mcp"] else "agent" if label in
                    {"spawn_agent", "followup_task", "send_message", "wait_agent", "list_agents"} else "tool")
            result = make(kind, label, "Tool result added to conversation history", visibleLine=self.line)
            for key in ("commandPreview", "resultPreview"):
                if key in public:
                    result[key] = public[key]
            if not events:
                if isinstance(output, str):
                    result["size"] = len(output)
                result["payloadTokens"] = call["resultPayload"] = {"input": call["argumentTokens"], "output": tokens}
                events = [result]
            self.step_event(call["owner"]["eventMap"], result, "tool", call)
        for event in events:
            event["visibleLine"] = self.line
            self.pending.append(event)
            if event["id"] in public["eventIds"]:
                self.step_event(call["owner"]["eventMap"], event, "tool", call)

    def record(self, row):
        ty = row.get("type")
        p = row.get("payload", {})
        if not isinstance(p, dict):
            return
        when = row.get("timestamp")
        tag = p.get("type")
        if ty == "session_meta":
            self.source_files.workspace = local_path(p.get("cwd"))
            if "history_base" in p:
                inherit_history(self, p)
            self.window = context_window(p.get("context_window")) or self.window
        elif ty == "world_state":
            self.sources.world_state(p)
        elif ty == "turn_context":
            if p.get("turn_id") and p["turn_id"] != self.turn:
                self.model_input_ms = timestamp_ms(when)
            self.turn = p.get("turn_id") or self.turn
            if model := model_name(p.get("model")):
                self.model = model
                self.set_turn_model(self.turn, model)
        elif ty == "token_usage_record":
            if p.get("thread_id", self.thread) == self.thread:
                if p.get("turn_id") and p["turn_id"] != self.turn:
                    self.model_input_ms = None
                self.turn = p.get("turn_id") or self.turn
                window = context_window(p.get("model_context_window"))
                self.window = window or self.window
                self.store_usage(p.get("usage"), p.get("thread_token_usage"), when, p.get("response_id"),
                                 ledger=True, model=attributed_model(p), window=window)
        elif ty == "event_msg":
            if tag == "task_started":
                self.model_input_ms = timestamp_ms(when)
                self.turn = p.get("turn_id") or None
                # A task marker also closes a legacy reply when only the new turn has an ID.
                self.pending_reply_start = self.turn is None or bool(self.requests and not self.requests[-1]["turnId"])
                self.pending_user_message = False
                if self.turn is None:
                    self.turn_models.pop(self.turn, None)
                window = context_window(p.get("model_context_window"))
                self.window = window or self.window
                self.turn_windows.pop(self.turn, None)
                if window and p.get("turn_id"):
                    self.turn_windows[self.turn] = window
            elif tag in {"task_complete", "turn_aborted"}:
                self.model_input_ms = None
            elif tag == "thread_settings_applied" and isinstance(p.get("thread_settings"), dict):
                turn = p.get("turn_id") or self.turn
                model = model_name(p["thread_settings"].get("model"))
                if turn is not None and model and turn not in self.turn_models:
                    self.set_turn_model(turn, model)
            elif tag == "model_reroute":
                if model := model_name(p.get("to_model")):
                    turn = p.get("turn_id") or self.turn
                    if self.turn_models.get(turn) != model:
                        self.turn_windows.pop(turn, None)
                    self.model = model
                    self.set_turn_model(turn, model)
                    if self.frozen is not None and self.frozen_turn == turn:
                        self.frozen_model = model
            elif tag == "token_count" and isinstance(p.get("info"), dict):
                info = p["info"]
                window = context_window(info.get("model_context_window"))
                self.window = window or self.window
                self.store_usage(info.get("last_token_usage"), info.get("total_token_usage"), when,
                                 model=attributed_model(info), window=window)
            elif tag == "item_completed" and isinstance(p.get("item"), dict):
                self.nested(p["item"], when)
            elif tag in {"exec_command_end", "mcp_tool_call_end"}:
                self.legacy_runtime(p, when)
            elif tag == "context_compacted":
                self.compaction(when, "event_msg.context_compacted")
        elif ty == "compacted":
            self.compaction(when, "compacted", p.get("replacement_history"), p.get("compaction_response_id"))
        elif ty == "response_item":
            if not self.new_history_item(p):
                return
            make = factory(self.line, when, f"response_item.{tag}")
            if tag in {"function_call", "custom_tool_call"}:
                if isinstance(p.get("call_id"), str) and p["call_id"] in self.step_calls:
                    return
                self.start_call(p, when)
                return
            elif tag in {"function_call_output", "custom_tool_call_output"}:
                self.result(p, when)
            elif tag == "reasoning" or (tag == "message" and p.get("role") == "assistant"):
                self.begin_response()
                self.step_draft["modelEnd"] = timestamp_ms(when)
                if tag == "message":
                    self.step_draft["assistantText"] = True
                if tag == "message" and (preview := reply_excerpt(p)):
                    self.step_draft["replyPreview"] = preview
                    self.step_draft["replyLine"] = self.line
            elif tag == "message" and p.get("role") in {"developer", "system", "user"}:
                user = p["role"] == "user"
                self.incoming(make("message" if user else "context", "Incoming message" if user else "Instructions",
                                   "Message added to conversation history"))
            elif tag == "additional_tools":
                self.incoming(make("context", "Tool catalog", "Tool definitions added"))
            elif tag == "agent_message":
                self.incoming(make("agent", "Subagent message", "Message added to conversation history"))
            if tag not in {"function_call_output", "custom_tool_call_output"}:
                add_item(self.history_tokens, p, self.history_evidence, self.history_tools,
                         self.sources, self.image_sources)

    def preview(self, identifier):
        if isinstance(identifier, str) and identifier.startswith("image:"):
            return self.image_sources.preview(identifier)
        return self.source_files.preview(identifier)

    def snapshot(self):
        with self.lock:
            with self.path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                identity = (stat.st_dev, stat.st_ino)
                if self.identity != identity or stat.st_size < self.position:
                    self.reset()
                    self.identity = identity
                stream.seek(self.position)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    self.line += 1
                    self.position += len(line)
                    try:
                        row = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if self.line == 1 and (
                        not isinstance(row, dict) or row.get("type") != "session_meta"
                        or row.get("payload", {}).get("id") != self.thread
                    ):
                        self.reset()
                        raise OSError("Rollout header mismatch")
                    if isinstance(row, dict):
                        self.image_sources.record = line, self.position - len(line), 0
                        try:
                            self.record(row)
                        finally:
                            self.image_sources.record = None
            self.update_title()
            theme, palettes = desktop_appearance(self.path.parents[4] / "config.toml")
            self.limits.refresh()
            return json.dumps({"threadId": self.thread, "title": self.title, "model": self.model,
                               "theme": theme, "palettes": palettes,
                               "definitionCatalogs": self.definition_catalogs,
                               "inputSources": self.source_files.catalogs,
                               "imageSources": self.image_sources.steps,
                               "tokenizer": TOKENIZER, "compositionKinds": COMPOSITION_KINDS,
                               "historyRevision": self.history_revision + self.limits.revision,
                               "compactionLimits": self.limits.entries,
                               "window": self.window, "updatedAt": self.updated, "requests": self.requests,
                               "steps": self.public_steps(), "stepAliases": self.step_aliases, "eventAliases": self.event_aliases,
                               "totals": self.totals, "composition": self.composition}, ensure_ascii=False).encode()


def preview_version():
    page, styles = hashlib.sha256(), hashlib.sha256()
    try:
        for filename in sorted(set(ASSETS.values())):
            stat = (ASSET_ROOT / filename).stat()
            group = styles if filename.endswith(".css") else page
            group.update(f"{filename}:{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}\n".encode())
    except OSError:
        return None  # An editor may briefly remove an asset while replacing it.
    return f"{page.hexdigest()[:16]}.{styles.hexdigest()[:16]}"


class Handler(BaseHTTPRequestHandler):
    def end_headers(self):
        if version := getattr(self, "preview_version", None):
            self.send_header("X-Inspector-Frontend", version)
        super().end_headers()

    def serve(self, body=True):
        self.preview_version = None
        hosts = {"localhost", "127.0.0.1"}
        port = self.server.server_port
        if self.headers.get("Host", "").lower() not in hosts | {f"{host}:{port}" for host in hosts}:
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path in ("/", "/index.html", "/api/session"):
            self.preview_version = preview_version()
        if path == "/api/session":
            try:
                payload = self.server.session.snapshot()
            except OSError:
                self.send_error(503, "Session unavailable")
                return
            mime = "application/json"
        elif path == "/api/source":
            query = parse_qs(urlsplit(self.path).query)
            ids = query.get("id", [])
            source = self.server.session.preview(ids[0] if len(ids) == 1 else None)
            payload = json.dumps(source, ensure_ascii=False).encode()
            mime = "application/json"
        elif path in ASSETS:
            asset = ASSET_ROOT / ASSETS[path]
            try:
                payload = asset.read_bytes()
            except OSError:
                self.send_error(404)
                return
            if asset.name == "index.html":
                marker = f'<meta name="inspector-frontend" content="{self.preview_version or ""}">'.encode()
                payload = payload.replace(b"</head>", marker + b"\n</head>", 1)
            mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if body:
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_GET(self):
        self.serve()

    def do_HEAD(self):
        self.serve(body=False)

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--thread", type=UUID, required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    thread = str(args.thread)
    try:
        path = rollout(thread)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not 0 <= args.port <= 65535:
        parser.error("Port must be between 0 and 65535.")
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.session = Snapshot(path, thread)
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
