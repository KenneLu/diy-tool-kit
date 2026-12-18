# -*- coding: utf-8 -*-
"""config_kit 隔离单元测试：原子写回、并发读写、BOM 容忍、键保活与凭据拦截。"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config_kit import load_json_config, save_json_config  # noqa: E402


class TestConfigKit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ck-ut-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_bom_read_no_bom_atomic_write_and_corrupt_fallback(self):
        cfg = self.root / "nested" / "config.json"
        cfg.parent.mkdir(parents=True)
        # 写入带 UTF-8 BOM 的配置
        cfg.write_bytes(b"\xef\xbb\xbf" + json.dumps({"port": 8080, "language": "en"}).encode("utf-8"))

        loaded = load_json_config(cfg, defaults={"host": "127.0.0.1", "port": 3080})
        self.assertEqual(loaded, {"host": "127.0.0.1", "port": 8080, "language": "en"})

        save_json_config(cfg, {"host": "127.0.0.1", "port": 9090}, merge_existing=True)
        raw = cfg.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "写盘必须为无 BOM UTF-8")
        # 未知键 language 自动保活
        self.assertEqual(json.loads(raw.decode("utf-8")), {"host": "127.0.0.1", "port": 9090, "language": "en"})

        # 损坏 JSON 时返回 defaults 深拷贝并回调 on_error
        cfg.write_text("{broken json", encoding="utf-8")
        errs = []
        fallback = load_json_config(cfg, defaults={"host": "127.0.0.1"}, on_error=errs.append)
        self.assertEqual(fallback, {"host": "127.0.0.1"})
        self.assertEqual(len(errs), 1)

    def test_preserve_keys_strip_keys_and_forbidden_keys(self):
        cfg = self.root / "config.json"
        save_json_config(cfg, {"language": "zh", "extra": "drop-me", "port": 3080}, merge_existing=False)

        # merge_existing=False + preserve_keys 仅保活白名单键
        save_json_config(cfg, {"port": 3081}, merge_existing=False, preserve_keys=("language",))
        self.assertEqual(json.loads(cfg.read_text(encoding="utf-8")), {"port": 3081, "language": "zh"})

        # strip_keys 剥离顶层与点号路径键
        save_json_config(
            cfg,
            {"port": 3082, "temp_token": "abc", "llm": {"model": "x", "api_key": "sk-secret"}},
            merge_existing=False,
            strip_keys=("temp_token", "llm.api_key"),
        )
        saved = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertNotIn("temp_token", saved)
        self.assertNotIn("api_key", saved["llm"])
        self.assertEqual(saved["llm"]["model"], "x")

        # forbidden_keys 拦截非空明文 api_key（顶层和嵌套均拦截，原磁盘文件不动）
        before = cfg.read_bytes()
        with self.assertRaises(ValueError):
            save_json_config(
                cfg,
                {"llm": {"api_key": "sk-live-123"}},
                merge_existing=False,
                forbidden_keys=("api_key",),
            )
        self.assertEqual(cfg.read_bytes(), before)

        # 空字符串不触发 forbidden_keys 误报
        save_json_config(
            cfg,
            {"llm": {"api_key": ""}},
            merge_existing=False,
            forbidden_keys=("api_key",),
        )
        self.assertEqual(json.loads(cfg.read_text(encoding="utf-8")), {"llm": {"api_key": ""}})

    def test_concurrent_reads_and_writes_never_corrupt_json(self):
        cfg = self.root / "concurrent.json"
        save_json_config(cfg, {"language": "en", "counter": 0}, merge_existing=False)
        errors = []

        def writer(wid: int):
            try:
                for step in range(25):
                    save_json_config(cfg, {f"w{wid}": step}, merge_existing=True)
                    data = load_json_config(cfg)
                    if not isinstance(data, dict) or data.get("language") != "en":
                        raise AssertionError(f"unexpected config state: {data}")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        self.assertEqual(errors, [])
        final = load_json_config(cfg)
        self.assertEqual(final["language"], "en")
        for i in range(6):
            self.assertEqual(final[f"w{i}"], 24)


if __name__ == "__main__":
    unittest.main()
