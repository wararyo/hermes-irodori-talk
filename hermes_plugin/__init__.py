"""Hermes Gateway に監督専用プラットフォームと締め切りフックを登録する。"""
import sys
from functools import partial

PLATFORM_NAME = "hermes-irodori-talk"
NO_DELIVERY = "Hermes Irodori Talk supervises voice processes only; it does not support message delivery."


def check_requirements():
    return sys.platform == "linux"


def _create_adapter(ctx, config, profile_home, data_dir):
    from .adapter import IrodoriTalkAdapter

    if profile_home is None:  # 検証用プローブなど、profile_home を持たない文脈
        from hermes_constants import get_hermes_home

        profile_home = get_hermes_home()
    return IrodoriTalkAdapter(config, ctx.get_config, data_dir, profile_home)


def _reject_target(_chat_id):
    return NO_DELIVERY


def register(ctx):
    # 登録時はこのプラグインのプロファイルのスコープにある。multiplexer で他のプロファイルとして
    # メソッドが呼ばれる後でも、自分の data_dir と profile を使うよう値を固定する。
    data_dir = ctx.state.data_dir
    profile_home = getattr(ctx.state, "profile_home", None)
    ctx.register_platform(
        name=PLATFORM_NAME, label="Hermes Irodori Talk",
        adapter_factory=partial(_create_adapter, ctx, profile_home=profile_home, data_dir=data_dir),
        check_fn=check_requirements,
        install_hint="Hermes Irodori Talk requires Linux, Hermes Gateway and separate runtime setup.",
        validate_target_ref_fn=_reject_target,
    )
    from .deadline import HOOK

    # settings やファイルの読み出しは、登録や doctor ではなく実際のフック呼び出しまで遅らせる。
    def check_deadline(**kwargs):
        from .settings import ConfigError, state_directory

        try:
            if ctx.get_config("runtime_enabled", False) is not True:
                return None
            HOOK.configure(state_directory(ctx.get_config, data_dir))
            return HOOK(**kwargs)
        except (OSError, ValueError, ConfigError):
            return None

    ctx.register_hook("pre_tool_call", check_deadline)
