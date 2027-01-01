# Модели

## Vosk (распознавание речи) — обязательно
Класть в `models/`, внутри должен быть `conf/model.conf`.
- Small RU (~46 МБ): https://huggingface.co/alphacep/vosk-model-small-ru
- Large RU (~1.8 ГБ): https://huggingface.co/alphacep/vosk-model-ru (0.42/0.54)
- Зеркало со всеми моделями: https://huggingface.co/datasets/nadaraun/vosk-models/tree/main

## Пунктуация — опционально (git НЕ нужен)

1. Зависимости:
```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements-punct.txt