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

## What this means for us

- "Control your computer from your phone" alone is not a differentiator any more.
- Gaps nobody in this table covers together: open source + any model + **real-time** phone
  cockpit (live screen, point by touch, talk, approve) + measured speed/success numbers +
  signed releases.
