"""人设的审批开关留在记忆库外。恢复或导入记忆不能顺带开启自动批准。"""
import json
import logging
from pathlib import Path

from ati.settings.model_choices import write_text_atomically


class GrowthMode:
    def __init__(self, directory: Path):
        self.path = directory / "growth_mode.json"
        self.automatic = False
        try:
            self.automatic = json.loads(self.path.read_text(encoding="utf-8")) == "automatic"
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            logging.getLogger("ati.settings").warning("自我认识审批设置读不了，使用逐条批准：%s", exc)

    def save(self, automatic: bool) -> None:
        write_text_atomically(self.path, json.dumps("automatic" if automatic else "manual") + "\n")
        self.automatic = automatic
