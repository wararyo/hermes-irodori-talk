"""Hermes Gateway に監督専用プラットフォームと締め切りフックを登録する。"""
from weakref import WeakSet

from . import host

PLATFORM_NAME = "hermes-irodori-talk"
NO_DELIVERY = "Hermes Irodori Talk supervises voice processes only; it does not support message delivery."


def check_requirements():
    return host.supported()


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
    adapters = WeakSet()

    def adapter_factory(config):
        adapter = _create_adapter(ctx, config, profile_home=profile_home, data_dir=data_dir)
        adapters.add(adapter)
        return adapter

    ctx.register_platform(
        name=PLATFORM_NAME, label="Hermes Irodori Talk",
        adapter_factory=adapter_factory,
        check_fn=check_requirements,
        install_hint="Hermes Irodori Talk requires Linux x86_64 or Windows x64, Hermes Gateway and separate runtime setup.",
        validate_target_ref_fn=_reject_target,
    )
    from .deadline import DeadlineHook

    # settings やファイルの読み出しは、登録や doctor ではなく実際のフック呼び出しまで遅らせる。
    def check_deadline(**kwargs):
        # runtime_enabled / state_dir は起動時に確定する。実行中の設定編集で締め切りを外さない。
        for adapter in tuple(adapters):
            if state_dir := adapter.deadline_state_dir:
                if block := DeadlineHook(state_dir)(**kwargs):
                    return block
        return None

    ctx.register_hook("pre_tool_call", check_deadline)
