# Landscape

Checked 2026-12-17. Every entry carries its source; re-check before relying on it
(see "Freshness" in AGENTS.md). Vendor pages and App Store listings are claims, not reviews.

## Desktop voice/screen agents

| Product | What | Notes | Source |
|---|---|---|---|
| OpenAI Skydive | ChatGPT Mac app mode, live screen video, voice/text, clicks and types | Launched 2026-12-14. ChatGPT Pro (not EEA/UK/CH) and Business Premium only. Mac only, Windows "coming". Pauses for review before sending messages or deleting files | [MacRumors](https://www.macrumors.com/2026/12/14/openai-skydive-real-time-mac-control/), [OpenAI help](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac) |
| Freefall | Open-source (MIT) voice + screen agent, any model | ~14.2k stars (third-party count). macOS 14+, Windows/Linux preview, unsigned DMG. Has an MCP server (`freefall mcp --http`) that drives the app; confirmations go only to the Mac app. No phone client | [GitHub](https://github.com/walidboulanouar/freefall), [star count](https://skillsllm.com/skill/freefall) |
| Agent S (Simular) | Open-source computer-use agent | ~13.2k stars; macOS, Windows, Linux | [GitHub](https://github.com/simular-ai/Agent-S) |
| Agent! (AgentiLoop) | Native Mac agent via Accessibility, many providers | ~664 stars | [GitHub](https://github.com/macOS26/Agent) |
| Apple Siri AI (macOS/iOS 27) | On-screen awareness and App Actions through apps that adopt them | English only at first; quality depends on third-party adoption. Platform-level competitor and integration point | [Apple support](https://support.apple.com/en-us/149045), [MacStories](https://www.macstories.net/stories/ios-and-ipados-27-review/6/) |

## Phone → computer agent control (our space: not empty)

| Product | What | Notes | Source |
|---|---|---|---|
| Claude Dispatch + computer use | Assign tasks from the iPhone to Claude on the Mac; QR pairing | Since 2026-03-23. Asynchronous ("step away, check later"). An early reviewer called it slow and "about 50/50" | [Anthropic](https://claude.com/blog/dispatch-and-computer-use), [MacRumors](https://macrumors.com/2026/03/24/claude-use-mac-remotely-iphone), [VentureBeat](https://venturebeat.com/technology/anthropics-claude-can-now-control-your-mac-escalating-the-fight-to-build-ai) |
| OpenAI Remote | Review, approve and start tasks on a connected computer from the phone; QR pairing | Separate from Skydive; unclear whether it drives Skydive | [OpenAI developers](https://developers.openai.com/training/walkthroughs/working-on-your-phone) |
| Astropad Workbench | Remote desktop for the AI era: iPhone/iPad/Mac apps, voice dictation | Since 2026-04; free tier time-limited | [MacRumors](https://www.macrumors.com/2026/04/08/astropad-workbench-app/) |
| Indie iPhone apps (Leash, Control, AllReins, Timo, AgentWatch…) | Approve/steer coding agents (Claude Code, Codex) from the phone; some show the Mac screen | App Store claims only | [Leash](https://apps.apple.com/app/id6781553106), [AgentWatch](https://apps.apple.com/app/id6761702872) |

## Models

| Item | Notes | Source |
|---|---|---|
| Gemini 3.5 Flash built-in computer use | Since 2026-06-24 computer use is a built-in tool of the main Flash model, with configurable confirmation for sensitive actions; no new benchmark scores published | [Google](https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-computer-use-gemini-3-5-flash/) |
| Gemini model IDs we use | Verified against the live API on 2026-12-16 with `models_probe`, not from memory: 3.5-flash-lite (fast lane), 3.8-flash (smart lane; rejects `minimal` thinking) | measured, see AGENTS.md |

## Subscriptions as model sources (checked 2026-12-17)

Can a user power Airtap with plans they already pay for? Live probes were run from this Mac on
2026-12-17; quotes are from the linked pages.

| Source | Usable from Airtap? | Evidence |
|---|---|---|
| OpenCode Zen, paid models | Yes, with a Console API key (`Authorization: Bearer`). Base `https://opencode.ai/inference`, chat at `/openai/v1/chat/completions`; `/zen/v1` serves the same list. Live `/models` lists `deepseek-v4.1-flash-ultra-fast` ($1.20/$4.80 per 1M, vision), `deepseek-v4.1-flash-fast`, `deepseek-v4.1-flash`, `gemini-3.5-flash-lite`, `gemini-3.8-flash`, Claude, GPT models | [Console models](https://opencode.ai/docs/zen/), live `GET /inference/v1/models` |
| OpenCode Zen, free models | **No.** "Free-tier chat models are only available from within OpenCode. Other harnesses receive HTTP `403`". The `Bearer public` probe returned 429 `FreeUsageLimitError` ("Free models work in OpenCode") | [Harnesses](https://opencode.ai/docs/console/harnesses/), live probe |
| OpenCode Go, decision models | **Yes, explicitly.** "Decision and embedding requests don't need `x-opencode-session`, so any client, such as a RAG library, a memory provider or a script, can call them with your Go key." Endpoints `/inference/go/systemone/v1/systemone` and `/inference/go/openai/v1/decisions`. Docs list `jev-1.14`, `gemini-decision-1`, `gpt-6-luna-decision`; live Go `/models` also lists `gemini-decision-2` (our reflex model). Decision models are billed at list price within the monthly limit ($10 Go, $40 Go Plus). The request shape (`instructions`) differs from Google's Decisions API (`criteria`): needs an adapter and a live test | [Go docs](https://opencode.ai/docs/console/go/), live `GET /inference/go/v1/models` |
| OpenCode Go, chat models | Gray. "Designed for OpenCode and other coding agents that produce similar types of requests. Traffic is monitored for abuse". Chat requires a stable `x-opencode-session` per conversation (probe without it: HTTP 400 `MissingSessionID`) and an own user agent. Airtap's planner traffic is not coding-agent traffic | [Go docs](https://opencode.ai/docs/console/go/#where-can-i-use-it), live probe |
| Claude Pro/Max via the official `claude` CLI | Gray, personal use only. "`claude -p` still draw[s] from your subscription limits" when signed in. But: "Developers building products or services ... including those using the Agent SDK, should use API key authentication", and third parties may not "route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users" or "collect, store, or intermediate Claude.ai credentials". The only defensible shape: the user opts in, Airtap spawns the unmodified `claude` binary already signed in on their Mac, and never touches tokens | [Claude support, 2026-10-30](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan), [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance) |
| Google Antigravity (`agy`) | **Not now.** The revised terms allow ACP/headless use of Google's unmodified runtime, but the consumer-plan FAQ says wrapping `agy` inside third-party applications "is not supported under consumer plans"; the conflict is open in [antigravity-cli#1493](https://github.com/google-antigravity/antigravity-cli/issues/1493). Account-ban risk | [The New Stack](https://thenewstack.io/google-antigravity-orchestration-terms/), issue #1493 |

CLI-subprocess sources (`claude -p`, `agy`) add process start-up to every call: smart lane only, and
only after measuring p50/p95 against the Gemini smart lane (~2.3 s).

## What this means for us

- "Control your computer from your phone" alone is not a differentiator any more.
- Gaps nobody in this table covers together: open source + any model + **real-time** phone
  cockpit (live screen, point by touch, talk, approve) + measured speed/success numbers +
  signed releases.
