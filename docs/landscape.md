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
| Gemini Live transcription | Live models list on 2026-12-17 includes `gemini-3.5-transcribe-live` and `gemini-transcribe-live-1`; only the latter is documented. Setup takes `inputAudioTranscription.languageCodes` (empty = auto-detect over 88 languages), `customVocabulary`, `mode` VERBATIM/SMART. Sessions: "continuous streaming for up to 10 minutes"; we saw an idle close at 60 s. Measured push-to-talk latency in decision 0001 (3.5: p50 ~265 ms; live-1: ~315 ms) | [Live transcribe](https://aistudio.google.com/docs/live-api/live-transcribe), [session management](https://aistudio.google.com/docs/live-api/session-management) (read 2026-12-17) |
| Apple on-device speech (macOS 26.6) | `SpeechTranscriber` has no Turkish locale; `DictationTranscriber` does (asset install), measured 7/10 on Turkish commands | measured 2026-12-17, decision 0001 |

## Subscriptions as model sources (checked 2026-12-17)

Can a user power Airtap with plans they already pay for? Live probes were run from this Mac on
2026-12-17; quotes are from the linked pages.

| Source | Usable from Airtap? | Evidence |
|---|---|---|
| OpenCode Zen, paid models | Yes, with a Console API key (`Authorization: Bearer`). Base `https://opencode.ai/inference`, chat at `/openai/v1/chat/completions`; `/zen/v1` serves the same list. Live `/models` lists `deepseek-v4.1-flash-ultra-fast` ($1.20/$4.80 per 1M, vision), `deepseek-v4.1-flash-fast`, `deepseek-v4.1-flash`, `gemini-3.5-flash-lite`, `gemini-3.8-flash`, Claude, GPT models | [Console models](https://opencode.ai/docs/zen/), live `GET /inference/v1/models` |
| OpenCode Zen, free models | **Yes, through OpenCode itself** (spec `opencode-free:<model>`). Direct API calls are refused: "Free-tier chat models are only available from within OpenCode. Other harnesses receive HTTP `403`". Running `opencode run` with a built-in agent works (the owner's Dot project drives the OpenCode server the same way). A custom agent with its own system prompt got "Free usage limit reached" while the built-in `plan` agent answered (probed 2026-12-17), so Airtap uses `--agent plan` and puts its instructions in the message. Each call carries OpenCode's own prompt (~9.6k input tokens). Live list on 2026-12-17: `deepseek-v4.1-flash-free`, `mimo-v2.6-flash-free`, `big-pickle`, `nemotron-3.5-super-vl-free`, `hy4-flash-free` and more (`opencode models`). After ~40 eval calls on 2026-12-17 the free model answered `FreeLimitGoActiveError` (the owner's Go subscription is active and at its weekly limit), so free usage is capped too. Free models may keep prompts ("Trial use only — do not submit personal or confidential data" on one): screen text goes to them | [Harnesses](https://opencode.ai/docs/console/harnesses/), [Dot](https://github.com/senoldogann/Dot/blob/main/src/dotagent/llm/opencode.py), live probe |
| OpenCode Go, decision models | **Yes, explicitly.** "Decision and embedding requests don't need `x-opencode-session`, so any client, such as a RAG library, a memory provider or a script, can call them with your Go key." Endpoints `/inference/go/systemone/v1/systemone` and `/inference/go/openai/v1/decisions`. Docs list `jev-1.14`, `gemini-decision-1`, `gpt-6-luna-decision`; live Go `/models` also lists `gemini-decision-2` (our reflex model). Decision models are billed at list price within the monthly limit ($10 Go, $40 Go Plus). The request shape (`instructions`) differs from Google's Decisions API (`criteria`): needs an adapter and a live test | [Go docs](https://opencode.ai/docs/console/go/), live `GET /inference/go/v1/models` |
| OpenCode Go, chat models | Usable (spec `opencode-go:<model>`, key `OPENCODE_GO_API_KEY`), chat-route models only (`deepseek-v4.1-flash`, `glm-5.3-flash`, `mimo-v2.6-flash`, `kimi-k3`; Claude, Qwen and GPT models sit on other routes). "Designed for OpenCode and other coding agents that produce similar types of requests. Traffic is monitored for abuse": Airtap sends a stable `x-opencode-session` per planner and `User-Agent: airtap/<version>`, as the docs ask (probe without the header: HTTP 400 `MissingSessionID`). The owner's key hit its weekly limit on 2026-12-17 (`GoUsageLimitError`, resets 2026-12-21; `GET /inference/go/v1/usage` reports rolling/weekly/monthly use) | [Go docs](https://opencode.ai/docs/console/go/#where-can-i-use-it), live probe |
| Claude Pro/Max via the official `claude` CLI | Opt-in, personal use (spec `claude-cli:<model>`; the owner chose it on 2026-12-17). Gray zone. "`claude -p` still draw[s] from your subscription limits" when signed in. But: "Developers building products or services ... including those using the Agent SDK, should use API key authentication", and third parties may not "route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users" or "collect, store, or intermediate Claude.ai credentials". The only defensible shape: the user opts in, Airtap spawns the unmodified `claude` binary already signed in on their Mac, and never touches tokens | [Claude support, 2026-10-30](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan), [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance) |
| Google Antigravity (`agy`) | **Yes, through the unmodified `agy` CLI** (spec `agy:<model>`). Terms section 6, rewritten around 2026-11-30/12-01, permits "running the unmodified Antigravity harness through its supported interfaces", including "using the Antigravity CLI in headless mode" and "calling it as a tool or subagent from another harness"; the live FAQ agrees ("running the unmodified Antigravity CLI in headless mode (`agy -p`)... is permitted"). Still prohibited: using Antigravity OAuth tokens "directly within third-party software" (so never read `acp_token.json` or call Cloud Code endpoints yourself), "modifying or bypassing the Antigravity runtime", "repurposing the Antigravity harness to act as a raw model proxy for an external agent loop" (undefined; the closest risk for a planner), and pooling accounts. Violations suspend Antigravity access, "no impact on your broader Google account". Models on 2026-12-17: Gemini 4 Neon/Carbon/Hydrogen, Claude Opus/Sonnet 5.5 (`agy models`). Each call carries ~11k tokens of Antigravity's prompt | [Terms](https://antigravity.google/terms), [FAQ](https://antigravity.google/docs/faq), [Headless](https://antigravity.google/docs/cli/headless) (read 2026-12-17); the 2026-11-12 answer in [antigravity-cli#1493](https://github.com/google-antigravity/antigravity-cli/issues/1493) predates the rewrite |

CLI-subprocess sources (`claude -p`, `agy -p`, `opencode run`) add process start-up to every call; their speed and
plan quality are measured with `airtap eval-plan` (evals/README.md) before any of them is routed by default.

## What this means for us

- "Control your computer from your phone" alone is not a differentiator any more.
- Gaps nobody in this table covers together: open source + any model + **real-time** phone
  cockpit (live screen, point by touch, talk, approve) + measured speed/success numbers +
  signed releases.
