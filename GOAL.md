# Clicky for Linux: Product Vision & Roadmap

## Overview
Clicky is an AI companion for the Linux desktop, heavily inspired by the macOS "Clickie" app. It operates as an intelligent, screen-aware agent capable of observing the screen, clicking interface elements, and executing complex, multi-step tasks in the background. Backed by a persistent AI session (via Antigravity/agy CLI or Claude Code), it leverages the Model Context Protocol (MCP) to seamlessly bridge the gap between LLMs and the local operating system.

## Core Features & Capabilities

### 1. Screen Awareness and Navigation
- **Vision Integration:** Continuously captures and analyzes screenshots of the active workspace to understand context, open applications, and user intent.
- **Smart Pointers:** Uses stylized UI overlays (vibrant blue triangles accompanied by rounded dialog bubbles) to point at and explain specific UI elements without interrupting the user's workflow.
- **Desktop Control:** Synthesizes actual mouse movements, clicks, and keyboard strokes (via X11/XTest) to operate local applications on the user's behalf.

### 2. The Companion UI
- **Always-on Companion:** A floating, click-through ghost cursor or widget that lives on the desktop without stealing focus.
- **State Indicators:** Rich visual feedback for the agent's current state (idle, listening, thinking, speaking) using custom Cairo animations like expanding click ripples, a pixel loading bar, and a dynamic halftone voice waveform.
- **Glassmorphic Chat Panel:** A translucent, beautifully styled interface for text-based interaction, triggered by a global hotkey.

### 3. Voice & Audio Interaction
- **Speech-to-Text (STT):** Push-to-talk voice commands via global hotkeys (e.g., `Super+\``) for frictionless activation.
- **Text-to-Speech (TTS):** Natural voice responses using free, high-quality cloud TTS providers (like `edge-tts`).
- **Voice Visualizer:** A dynamic, dot-matrix halftone waveform that animates in real-time based on the audio output amplitude.

### 4. Background Task Automation & Parallel Processing
- **Headless Agents:** The ability to assign complex, long-running workflows (e.g., video editing, deep research, file organization) that run entirely in the background.
- **Multi-Agent Orchestration:** Running multiple specialized agents simultaneously, allowing Clicky to compile a PDF report while you continue coding in another window.

### 5. Advanced Integrations (Powered by MCP)
- **Web-Based Automation:** Browsing the web, scraping data, and interacting with complex web apps (e.g., Amazon shopping, recipe gathering) via browser automation MCP servers.
- **Local File & Data Management:** Sorting files, moving screenshots, analyzing documents, and maintaining a clean filesystem autonomously.
- **Custom App Building & Data Sync:** Scraping data from screenshots to build visual dashboards or automatically updating Google Sheets via Workspace integrations.

## Development Roadmap

### Phase 1: UI/UX Foundation (Current Phase)
- [x] Basic GTK overlay architecture and click-through companion window.
- [x] Glassmorphic CSS styling for chat panels and menus.
- [x] `edge-tts` integration for free, natural voice responses.
- [x] Custom animations: Click ripples, Drag arrows, Halftone voice bar, Pixel loading bar.
- [x] Companion detaches from trailing the cursor to travel to whatever it's pointing at
      (ease-in-out: zero velocity at both ends, peak speed at the midpoint), holds there
      with its dialog bubble describing it, then resumes trailing the mouse once done.
- [x] Voice "listening" indicator (halftone bar + label) anchored just under the companion
      while the mic is recording, not only while it's speaking.
- [ ] **Next up:** Refine the pointing system (`overlay.py`) to use the signature blue triangles with attached dialog bubbles for UI highlighting.

### Phase 2: Agentic Control & OS Interaction
- [x] Screen capture and vision analysis loop.
- [x] Bridge server for executing local XTest clicks/drags based on LLM coordinates.
- [ ] Harden security and boundary limits for OS execution.
- [ ] Improve coordinate mapping precision and multi-monitor support.

### Phase 3: Extensibility & MCP Integration
- [ ] Integrate a Browser Automation MCP (Puppeteer/Playwright) for complex web tasks.
- [ ] Integrate a File System MCP for robust local file organization.
- [ ] Implement parallel job queues in `app.py` for detached background tasks.

### Phase 4: Customization & "OpenClickie" Parity
- [ ] Allow users to easily hot-swap local LLMs (e.g., Ollama) or custom API keys for privacy.
- [ ] Build a plugin/skill system allowing users to define custom Python macros for specific industry needs.
