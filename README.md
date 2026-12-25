# Session Inspector for Codex

See how the context window fills up in a local Codex chat. Inspect each model step, compare cached and new input, and see which tool results took up space. Model input and output totals come from Codex. The per-category breakdown is an estimate.

## Install

Use Codex Desktop with local chats, the Codex CLI, Git and Python 3.11 or later on macOS. Run these commands in a terminal to add this repository as a plugin marketplace and install the inspector.

```sh
codex plugin marketplace add gdifer12/codex-session-inspector
codex plugin add session-inspector@session-inspector-local
```

For more accurate text estimates, run the optional tokenizer setup once. If you already cloned this repository, run only the last command from its root.

```sh
git clone https://github.com/gdifer12/codex-session-inspector.git
cd codex-session-inspector
python3 -B local_tokens.py --install
```

The panel works without this step. To run the standalone preview or the tests (`python3 -B -m unittest discover`), use the cloned repository.

**Privacy.** The inspector runs locally and reads Codex session logs. The panel can show prompts, tool output, images and instruction files. Check what is visible before sharing a screenshot or recording. Never attach a private session log to a public issue.

## Open in Codex

In a local chat, open the right panel’s **+** (Add tab), then choose **Plugins → Session inspector**. The tab reads that chat’s rollout as it grows. Each chat has its own selection. The header provides **Overview**, **Activity**, session totals and the theme chooser.

Use the reload icon beside **Live** after updating the plugin or to reconnect this tab. The inspector looks up the enabled installation in Codex, starts a fresh MCP worker for this tab, and checks its version against the manifest and the interface served by that worker. It reloads the panel in place and shows the verified version once the chat connection responds. Your selected step or live-follow mode is restored. In the standalone browser preview, the same icon reloads the local page.

The optional tokenizer command installs a pinned version of tiktoken and verifies the o200k_base vocabulary under `~/.local/share/session-inspector/`. It needs network access once. Use the same Python 3 as the MCP server. Repeat setup after changing the Python minor version, then reload the panel. The reader works offline. If the package or vocabulary is unavailable, **Breakdown** identifies the fallback estimate of one token per four UTF-8 bytes, rounded up for each text block.

The plugin bundles the interface and starts its Python 3 reader over stdio on demand. The desktop host supplies the chat ID. A new local chat can show a waiting state until its first rollout is available. The charts update through the MCP Apps bridge. A local server and browser URL are only needed for the standalone version below.

If a chat that was already open at installation shows **Couldn't display Session inspector**, open **Plugins → Session inspector**, switch it off and back on, then return to that chat and select **Try again**. In desktop build 26.1120.50957 the picker could list the plugin while the running chat still reported `unknown MCP server 'session_inspector'`. When checking an installation, open the tab in the affected chat and verify that its `session_snapshot` call succeeds.

## Standalone browser preview

Run the same inspector from this directory with the ID of a local Codex chat:

```sh
python3 -B server.py --thread <thread-uuid> --port 47831
```

Open the printed loopback address in the chat’s right-hand browser tab. **Overview** plots one point per model step. A label such as **#738–739** identifies the two rollout readings for the same inference. Following either number opens that step. Previous and Next advance one complete step at a time.

The standalone preview checks its frontend files on the regular 2.5-second poll. Stylesheet edits apply in place. Edits to HTML or JavaScript reload the page at the selected view and step.

**Overview** opens on **All** with the latest step selected. The chart and step details follow new steps automatically. Click an arrow below the chart to move one step, or hold it to keep moving. Moving back pauses following. Reaching the latest step resumes it, even while you hold the right arrow. Links to a specific step open at that step. Double-click or double-tap to open **Nearby** around a point. With the chart focused, use the arrows to select, Enter to zoom in and Escape to return to All.

On **Input by step**, the filled areas show input and the bars below show output. Click or drag either to select a step. Both share the same cursor. Output bar heights use the largest output in the visible range as their scale. The selected step’s exact output appears next to **Output**. In **By cache**, the gradient shows cached tokens and the orange area shows new tokens at each step.

The blue double arrows jump to the first or latest step. A starts at the first measured step and moves to the first measured input after each recorded compaction. When browsing earlier steps, A follows the most recent compaction up to the selected step. **Pin** beside **Nearby** fixes A at the selected step across compactions. Click **Pin** again on A to resume automatic comparison. In **Nearby**, an arrow beside A indicates an offscreen point.

On the right, the percentage shows the selected input as a share of that step’s context window. The gray bracket shows selected input minus input at A. The blue bracket shows the distance from selected input to the compaction line. Codex checks total token usage, so this distance cannot predict exactly when compaction will occur. An ≈ marks a reference or observed value. Hover over each figure for details.

On **Input by step**, vertical dashed lines separate replies. A short solid tick at the top marks a follow-up message within a reply. The highlighted region covers the selected reply, and **Reply 6 · 3/85** means the third of 85 recorded steps in the sixth reply. Use the checkbox beside **Reply** to show or hide all three markings. Hover over a divider to see where the next reply starts. In dense histories, closely spaced dividers are shortened. **Nearby** shows them at full spacing.

The horizontal dashed line on **Input by step** shows the recorded total-token **Auto-compact limit**. When the runtime log lacks a reading for the selected step, **Compaction reference** labels a known limit from the same turn or model. If only a compaction request is recorded, the line shows its measured input and step number. The markers along the horizontal axis identify when compaction took place. Sessions without either kind of evidence show no line.

The **Step** panel shows measured model input and output, cached and uncached input, and the model name. **From previous step** shows tool results recorded in the input history since the preceding response began. A late return can originate from an older step. **Called this step** groups each model call with its commands or MCP events, recorded excerpts and estimated returned text tokens. A return appears again on the step receiving it. The input delta compares consecutive measured model inputs. The arrows below the ledger select adjacent steps.

In the full Step view, **Context window** compares the selected step’s input (**Before**) with the next measured input (**After**). Both bars use the same token scale. Each track shows its recorded window size. When the log omits that size, the panel labels the shared scale and plots the measured input on it. **By cache**, **By type** and **By model** use the same colors and selection as Overview. The latest step waits for the next measurement and updates in place when it arrives.

The Step header in both **Overview** and **Inspect full step** shows elapsed seconds for the selected step. **model** estimates the time from the last recorded input boundary to the end of the model response. **tools** counts the time between each call issued by the step and its recorded return. Overlapping intervals count once. A step with no calls shows **0s** for tools. A dash means the journal lacks a timing boundary or a tool result is still pending.

**Inspect full step** beside the step number opens the full view. **Evidence** independently expands the issuing step, source lines, available excerpts and other recorded events. A command or result can have a recorded size even when an excerpt is unavailable.

The same URL adapts to a narrow panel or wide view. A URL can pin a selection, for example `?request=739&view=overview&range=near`. The session icon opens totals. The **Codex** theme follows the local desktop palette, including custom colors and system appearance. **Light** and **Dark** pin the corresponding palette. Chart categories without a desktop color have their own swatches. Keep the local server running for live updates.

The server reads the selected chat from `~/.codex/sessions`. **By cache** divides measured input into cached and new tokens. In Overview, the **Context window** bar shows the latest step. Its **New (session)** counter sums uncached input tokens across all measured steps in this chat, counting each step once. **By model** labels each step with its recorded model. **Session usage by model** lists measured input and output totals across unique steps.

**By type** estimates the input at the start of each model response. The chart keeps all nonzero categories. The legend shows up to six of the largest categories in chart order. If there are more, **More** opens the same full list as **Breakdown** for the selected step or **How counted** for the latest input. In the full step comparison, the legend uses the larger of each pair of values and **More** lets you inspect either reading.

Visible text is counted locally with o200k_base, a proxy for the model’s tokenizer. After estimating Skills, MCP, Tools, Messages and Instructions, the inspector divides the remaining measured input into four categories. Expand the first three in **Breakdown** to see how their estimates changed by input step.

- **Reasoning** uses the recorded reasoning output of earlier responses, starting with the following input. Compaction resets the accumulated estimate.
- **Images** estimates input growth when new image blocks arrive, including user attachments and tool results.
- **Agents** estimates the opaque part of incoming subagent messages. Visible message text stays in Messages.
- **Unknown** is the measured input left after attribution, including ambiguous growth.

Images and Agents use positive growth in the unexplained balance after subtracting the previous response’s recorded reasoning and a 22-token allowance for typical overhead. This allowance is an empirical median from ordinary steps in a sample session. It can vary across models and sessions. The inspector leaves ambiguous growth in Unknown when both sources arrive together or no previous balance is available. These estimates apply to the step as a whole. Their combined total with Reasoning cannot exceed the remaining measured input.

Expand **Images** in **Breakdown** to see previews grouped by input step, with their source and pixel dimensions. Images received together share a single token estimate. Select a thumbnail to open the original, then choose **1:1** for actual pixels or **Fit** to see the whole image. Escape returns to the list.

The panel requests image bytes only for visible previews. The reader accepts inline PNG, JPEG, GIF and WebP images up to 20 MiB each from the selected session log. It never follows image links or reads paths supplied by the transcript. Unsupported or missing images are marked unavailable.

Expand **Skills** to see the catalog descriptions, skill text included directly in the prompt, and observed file reads. Catalog rows count the descriptions shown to the model. A read with a dash means the inspector could not isolate that file's text in the returned result. **Instructions** groups project and global rules, model instructions, permissions and other context by source. The rows show estimates before any scaling.

Expand **Instructions → Global AGENTS.md** to see distinct global texts when the journal separates them from project rules. Each version lists the steps where it entered the recorded history. **Current at this step** marks the most recent global text for the selected step. Repeated copies contribute to the estimate each time. After compaction, only copies in the rebuilt history count, and a returning version keeps its number and first recorded step. The journal reports cache usage for the whole input, so it cannot tell how many tokens from each version were uncached.

Select **Version** to read the global instructions recorded in the journal, even if the local file has changed. The document icon with **+** and **−** compares that version with its predecessor. Use **From** and **To** to compare any two versions recorded by the selected step, including earlier versions removed by compaction. Large comparisons can be unavailable while individual versions remain readable.

Select a linked skill or project instruction to read the current local file. Links require a recorded skill path confirmed by the chat's skill catalog or an exact text match for an AGENTS.md section. Local file previews show up to 256 KiB. **‹ Input by type** or Escape returns to the expanded list.

In Desktop hosts that support opening local files, use the **↗** button to open the source in a side panel tab. Desktop can reuse an existing tab. The inspector rechecks the original file before opening it. For diffs and recorded versions without a matching file, the button creates a read-only copy in a private temporary directory. The inspector clears these copies on reload, view eviction or normal server shutdown. The standalone browser preview opens the displayed text in a new tab.

Expand **Tools** to see three estimates and their shares of Tools. Text already attributed to **Skills** or **MCP** is excluded from Tools.

- **Definitions** counts descriptions of namespaces, functions and parameters, plus the visible list of deferred tools. Expand a namespace to inspect individual tools. Under **functions → exec**, you can also inspect sections such as **Web** and **Image generation**. The journal does not reveal the exact token cost of the model’s tool schemas.
- **Calls** counts arguments, including code sent to tools. For an encrypted message to a subagent, the inspector uses output tokens minus reasoning tokens only when the response contains a single call and no assistant text, and both measurements are available. Otherwise it leaves the size unknown. It never counts the encrypted string as text.
- **Results** counts returned text retained in the input. A result can arrive several steps after the call. The call and its result first contribute to input on the steps that receive them.

If the estimate exceeds the measured input, **Scaled to fit** preserves the estimated proportions within the measured total. **Breakdown** shows both the original and scaled estimates and the excess. The rows inside **Tools** show the original estimates. The remaining share is indeterminate in this case.

For a fork with `history_base`, the reader follows local parent logs up to their recorded boundaries. It inherits counts, tool names and deduplication identifiers. Parent steps, previews and usage totals stay in the parent. If the chain is missing or inconsistent, **Breakdown** flags incomplete history and uses only local records. Reload after restoring the missing log.

The breakdown lists image blocks and opaque items separately when present. Their individual input-token counts are unavailable. For identified compaction requests whose input is unavailable, the inspector preserves the measured total.

**Activity** puts the event type filter, sort field and direction arrow on one line. **Time** starts with the newest event. **Frequency** groups events by name and type and sorts by occurrence count. Open a group to inspect its events. The arrow switches between descending (↓) and ascending (↑) without changing the selected field.

**Input tokens**, **Output tokens** and **Total tokens** sort events across all pages or within an open group. They use the estimated argument and result sizes shown in each row. **Total tokens** shows their sum only when both estimates are available. Missing values (—) sort last in either direction. **Step I/O** separately sums measured model input and output once per step with a matching event. A step may contribute to several groups. **Tool I/O** shows how many occurrences supply each estimate.

The rows chooser offers 10, 25, 50, 100 or All, with 25 as the default. Rows scroll inside the panel while its filters and page controls remain visible.
