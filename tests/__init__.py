import os
import tempfile

# Windows の TEMP は短縮形 (C:\Users\LONGNA~1\...) のことがある。本番の処理は正規の絶対パスだけを受け付けるので揃える。
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())
