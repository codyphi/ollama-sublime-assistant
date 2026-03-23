# Ollama Sublime Assistant

A Sublime Text plugin that streams AI responses directly into your editor,
powered by a local Ollama model. No API keys. No internet required.

## Requirements

- Sublime Text 3 or 4
- [Ollama](https://ollama.com) running locally (or via Docker)
- A pulled model (tested with `qwen2.5-coder:7b`)

## Setup

### 1. Run Ollama

Via Docker:
```bash
docker run -d \
  --name ollama \
  -p 11434:11434 \
  -v ollama:/root/.ollama \
  ollama/ollama

docker exec -it ollama ollama pull qwen2.5-coder:7b
```

Or install Ollama directly from [ollama.com](https://ollama.com) and run `ollama serve`.

### 2. Install the plugin

Clone or download this repo into your Sublime Text Packages/User directory:

**macOS**
```bash
cd ~/Library/Application\ Support/Sublime\ Text/Packages/User
git clone https://github.com/yourusername/ollama-sublime-assistant .
```

**Linux**
```bash
cd ~/.config/sublime-text/Packages/User
git clone https://github.com/yourusername/ollama-sublime-assistant .
```

**Windows**
```
%APPDATA%\Sublime Text\Packages\User
```

### 3. Set your model

Edit `OllamaAssistant.py` and update the `MODEL` variable at the top:
```python
MODEL = "qwen2.5-coder:7b"  # must match `ollama list` exactly
```

## Usage

| Command | Shortcut | Description |
|---|---|---|
| Ask (free prompt) | `Ctrl+Shift+O` | Type a question, response inserted at cursor |
| Ask about Selection | `Ctrl+Shift+A` | Selected text becomes the prompt |
| Explain Code | `Ctrl+Shift+E` | Explains selected code as a comment block |
| Refactor | `Ctrl+Shift+R` | Rewrites selected code, cleaner version below |
| Fix Bugs | `Ctrl+Shift+F` | Fixes selected code, corrected version below |
| Stop Generation | `Ctrl+Shift+.` | Cancels active stream immediately |
| Clear History | Command palette | Wipes conversation history |

All commands are also available via `Ctrl+Shift+P` → type "Ollama".

## How it works

Responses stream token-by-token directly into your active file at the cursor
position. Conversation history is maintained across commands and persisted to
disk, so context survives editor restarts.

## License

MIT
