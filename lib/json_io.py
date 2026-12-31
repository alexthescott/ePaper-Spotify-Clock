import json
import os
from typing import Any, Dict, Optional

from lib.clock_logging import logger


class LocalJsonIO:
    """Keeps what each half of the screen last showed, for when Spotify can't be reached."""
    file_path = 'cache/context.json'

    def write_json_ctx(self, ctx: Dict[str, Any], use_right_side: bool) -> None:
        position = self._position(use_right_side)
        others = [c for c in self._read_all() if c['position'] != position]
        text = json.dumps({'context': others + [{**ctx, 'position': position}]})
        try:
            with open(self.file_path, 'w', encoding='utf-8') as f:
                f.write(text)
        except OSError as e:
            logger.error("error writing %s -> %s", self.file_path, e)

    def read_json_ctx(self, use_right_side: bool) -> Optional[Dict[str, Any]]:
        position = self._position(use_right_side)
        saved = next((c for c in self._read_all() if c['position'] == position), {})
        return saved if 'track_name' in saved else None

    @staticmethod
    def _position(use_right_side: bool) -> str:
        return 'right' if use_right_side else 'left'

    def _read_all(self) -> list:
        if not os.path.exists(self.file_path):
            return []
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                return json.load(f)['context']
        except (OSError, json.JSONDecodeError, KeyError) as e:
            logger.error("error reading %s -> %s", self.file_path, e)
            return []
