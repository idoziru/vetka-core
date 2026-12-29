# vetka-asr: лицензии и исходники

`vetka-asr` — отдельная программа расшифровки голоса. Она собрана с библиотекой TinyASR и распространяется по GPL-3.0-or-later (файл `LICENSE`). Бот vetka распространяется по MIT: он запускает её отдельным процессом, общего кода у них нет.

| Часть | Откуда | Лицензия |
|---|---|---|
| `src/main.rs`, `build.rs` | этот репозиторий, папка `asr/` | GPL-3.0-or-later |
| TinyASR | https://github.com/dkaraush/tinyasr, коммит `8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0` | GPL-3.0-or-later, дополнительное разрешение — `LICENSE-EXCEPTION.md` |
| модель `en-ru-uk.tzf` | https://huggingface.co/TelegramMessenger/TinyASR, ревизия `fd84d0d9d53869464859e521b7e783ddae89f056` | GPL-3.0; исходная модель float32 и обучение — `checkpoints/float32/en-ru-uk`, `train/` там же |
| `silero_vad.onnx` | та же ревизия; автор — https://github.com/snakers4/silero-vad | MIT |
| libopus 1.6.1 | https://downloads.xiph.org/releases/opus/ | BSD-3-Clause, файл `LICENSE-opus` |
| крейты `ogg`, `byteorder` | crates.io, версии и суммы — `Cargo.lock` | BSD-3-Clause; Unlicense или MIT |

Полные исходники, из которых собрана программа, лежат в образе рядом с ней: `/opt/vetka-asr/source/`. Как собрать самому — стадия `asr` в `Dockerfile`.

## Лицензия Silero VAD

```
MIT License

Copyright (c) 2020-present Silero Team

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
