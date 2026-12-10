"""帧藏内置 Agent：配置存储、模型调用、工具集与一轮对话的编排。

模块划分：
  secrets.py  API Key 的 DPAPI 加密存储
  llm.py      OpenAI 兼容调用（DeepSeek / 方舟 / Ollama / 自定义）
  tools.py    工具注册表（直接调 db，不走 HTTP）
  core.py     模型 → 工具 → 回灌 → 作答 的两轮编排
"""
