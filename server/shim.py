"""duplex.cpp の C シム (duplex.h, API v1) への ctypes バインド。1スレッドからだけ呼ぶこと。"""
import codecs
import ctypes as C
import os
import sys

import numpy as np

_i, _p, _s = C.c_int32, C.c_void_p, C.c_char_p
_ints, _floats = C.POINTER(_i), C.POINTER(C.c_float)
_API = {
    "api_version": (_i, []),
    "set_global_log_enabled": (None, [_i]),
    "get_last_error_message": (_s, [_p]),
    "create": (_p, [_s, _s, _s, _i, _i, _i, _i, _i, _s, _i]),
    "destroy": (None, [_p]),
    "get_sample_rate": (_i, [_p]),
    "supports_audio_stream": (_i, [_p]),
    "supports_partial_rollback": (_i, [_p]),
    "get_n_ctx_seq": (_i, [_p]),
    "tokenize": (_i, [_p, _s, _i, _ints, _i, _i, _i]),
    "token_to_piece": (_i, [_p, _i, _s, _i]),
    "is_eog": (_i, [_p, _i]),
    "memory_clear": (None, [_p]),
    "seq_rm": (_i, [_p, _i, _i, _i]),
    "decode_tokens": (_i, [_p, _ints, _i, _i, _i, _i]),
    "get_logits_subset": (_i, [_p, _ints, _i, _floats]),
    "sample_next_seq": (_i, [_p, _i, C.c_float, _i, C.c_uint32]),
    "sampler_reset": (_i, [_p, _i]),
    "audio_begin": (_i, [_p, _i, _i, _i, _s]),
    "audio_push_and_sync": (_i, [_p, _i, _floats, _i, _i, _ints]),
    "audio_end": (None, [_p, _i]),
}


class ShimError(RuntimeError):
    pass


class Shim:
    def __init__(self, lib_path, model, mmproj, backend_dir, n_ctx=6144, n_gpu_layers=99, n_seq=2):
        folders = [backend_dir, os.path.dirname(lib_path)]
        if sys.platform == "win32":
            self._dirs = [os.add_dll_directory(d) for d in folders if d]
            os.environ["PATH"] = os.pathsep.join(folders + [os.environ.get("PATH", "")])
        self._lib = C.CDLL(lib_path)
        for name, (res, args) in _API.items():
            fn = getattr(self._lib, f"duplex_kv_{name}")
            fn.restype, fn.argtypes = res, args
        if self._lib.duplex_kv_api_version() != 1:
            raise ShimError("duplex.cpp シムの API 版が 1 ではありません")
        self._lib.duplex_kv_set_global_log_enabled(0)
        err = C.create_string_buffer(1024)
        self._h = self._lib.duplex_kv_create(model.encode(), mmproj.encode(), backend_dir.encode(), n_ctx, n_seq, n_gpu_layers, 1, 0, err, len(err))
        if not self._h:
            raise ShimError(f"モデルを読み込めません: {err.value.decode('utf-8', 'replace')}")
        if not (self._lib.duplex_kv_supports_audio_stream(self._h) and self._lib.duplex_kv_supports_partial_rollback(self._h)):
            raise ShimError("このモデルは音声の逐次入力か、KVの部分的な巻き戻しに対応していません")
        if self._lib.duplex_kv_get_sample_rate(self._h) != 16000:
            raise ShimError("モデルの入力が16kHzではありません")
        self.limit = self._lib.duplex_kv_get_n_ctx_seq(self._h)  # 1シーケンスで実際に使える長さ

    def _check(self, name, rc):
        if rc < 0:
            msg = self._lib.duplex_kv_get_last_error_message(self._h)
            raise ShimError(f"{name}: rc={rc} {(msg or b'').decode('utf-8', 'replace')}")
        return rc

    def tokenize(self, text, special=True, bos=False):
        raw = text.encode()
        buf = (_i * (len(raw) + 16))()
        n = self._check("tokenize", self._lib.duplex_kv_tokenize(self._h, raw, len(raw), buf, len(buf), bos, special))
        return list(buf[:n])

    def piece(self, token):
        buf = C.create_string_buffer(256)
        n = self._lib.duplex_kv_token_to_piece(self._h, token, buf, len(buf))
        return buf.raw[:max(0, n)]

    def is_eog(self, token):
        return bool(self._lib.duplex_kv_is_eog(self._h, token))

    def clear(self):
        self._lib.duplex_kv_memory_clear(self._h)

    def rollback(self, seq, pos):
        if not self._lib.duplex_kv_seq_rm(self._h, seq, pos, -1):
            raise ShimError(f"seq_rm に失敗しました (seq={seq}, pos={pos})")

    def decode(self, tokens, pos, seq, logits=False):
        if not tokens:
            return pos
        return self._check("decode", self._lib.duplex_kv_decode_tokens(self._h, (_i * len(tokens))(*tokens), len(tokens), pos, seq, logits))

    def logits(self, tokens):
        out = (C.c_float * len(tokens))()
        self._check("logits", self._lib.duplex_kv_get_logits_subset(self._h, (_i * len(tokens))(*tokens), len(tokens), out))
        return list(out)

    def sample(self, seq, temperature, top_k, seed):
        return self._check("sample", self._lib.duplex_kv_sample_next_seq(self._h, seq, temperature, top_k, seed))

    def sampler_reset(self, seq):
        self._lib.duplex_kv_sampler_reset(self._h, seq)

    def audio_begin(self, seq, pos, step_ms, prefix):
        return self._check("audio_begin", self._lib.duplex_kv_audio_begin(self._h, seq, pos, step_ms, prefix.encode()))

    def audio_push(self, seq, pcm, pos):
        """音声を足し、溜まった分をすべてKVへ入れる。(新しい位置, 増えた行数) を返す。"""
        data, total = np.ascontiguousarray(pcm, np.float32), 0
        rows = _i(0)
        while True:
            pos = self._check("audio_push", self._lib.duplex_kv_audio_push_and_sync(
                self._h, seq, data.ctypes.data_as(_floats) if data.size else None, data.size, pos, C.byref(rows)))
            if rows.value <= 0:
                return pos, total
            total += rows.value
            data = data[:0]

    def audio_end(self, seq):
        self._lib.duplex_kv_audio_end(self._h, seq)

    def close(self):
        if self._h:
            self._lib.duplex_kv_destroy(self._h)
            self._h = None


def utf8_decoder():
    """トークン境界で切れたUTF-8をつなぐデコーダー。"""
    return codecs.getincrementaldecoder("utf-8")("replace")
