"""ランチャーを Gateway アダプターの寿命に結び付ける。"""
import asyncio
import logging
import sys

from gateway.config import Platform
from gateway.platforms.base import BasePlatformAdapter, SendResult

from . import NO_DELIVERY, PLATFORM_NAME, check_requirements
from .runtime import RuntimeLayout, launcher_env
from .settings import ROOT, ConfigError, load_settings
from .supervisor import Supervisor

_LOG = logging.getLogger(__name__)
DISABLED_HINT = ("after setup and consent, set runtime_enabled to true, "
                 "then turn the platform off and on or restart Gateway")


class IrodoriTalkAdapter(BasePlatformAdapter):
    DEGRADED_STATUS_CODE = "voice_runtime_not_ready"

    def __init__(self, config, get_config, data_dir, profile_home):
        super().__init__(config, Platform(PLATFORM_NAME))
        self._get_config, self._data_dir, self._profile_home = get_config, data_dir, profile_home
        self._lock = asyncio.Lock()
        self._supervisor = None
        self._launch_state_dir = None
        self._starting = None
        self._attached = False
        self._idle_state = "stopped"

    @property
    def state(self):
        return self._supervisor.state if self._supervisor is not None else self._idle_state

    @property
    def deadline_state_dir(self):
        # 起動設定の切り替えには Gateway 再起動が必要。回収完了まで同じ状態をフックに見せる。
        supervisor = self._supervisor
        return self._launch_state_dir if supervisor is not None and supervisor.active else None

    @property
    def send_path_degraded(self):
        return self.state != "ready"

    @property
    def DEGRADED_STATUS_MESSAGE(self):
        message = (DISABLED_HINT
                   if self.state == "disabled" else "see the Gateway log")
        return f"voice runtime is {self.state}; {message}"

    def _publish(self):
        if self._attached:
            self._mark_connected()

    async def connect(self, *, is_reconnect=False):
        if not self.config.enabled or not check_requirements():
            return False
        async with self._lock:
            if not self._attached:
                self._attached = True
                self._idle_state = "starting"
                self._publish()
                if self._supervisor is None:
                    self._starting = asyncio.create_task(self._start_runtime(), name=PLATFORM_NAME)
        # True は監督の受付を示す。モデルの読み込みで Gateway を待たせない。
        return True

    def _disable(self):
        # runtime_enabled は接続時にしか読まない。後から有効にしても起動しない理由をログに残す。
        self._idle_state = "disabled"
        _LOG.warning("Irodori voice runtime not started: runtime_enabled is false; %s", DISABLED_HINT)

    async def _start_runtime(self):
        try:
            gate = self._get_config("runtime_enabled", False)
            if gate is False:
                self._disable()
                return
            options = load_settings(self._get_config, self._data_dir)
            if not options.runtime_enabled:
                self._disable()
                return
            await asyncio.to_thread(RuntimeLayout(options).validate)
            self._supervisor = Supervisor(
                (sys.executable, "-I", "-B", str(ROOT / "scripts/launch_native.py")), cwd=ROOT,
                env=launcher_env(options, self._profile_home), startup_grace=options.startup_timeout,
                on_state_change=self._publish,
            )
            self._launch_state_dir = options.state_dir
            self._supervisor.start()
        except ConfigError as error:
            self._idle_state = "failed"
            _LOG.error("Irodori configuration error: %s", error)
        except Exception as error:
            self._idle_state = "failed"
            _LOG.error("Irodori supervisor start failed (%s)", type(error).__name__)
        finally:
            self._publish()

    async def disconnect(self):
        async with self._lock:
            self._attached = False
            if self._starting is not None:
                self._starting.cancel()
                await asyncio.gather(self._starting, return_exceptions=True)
                self._starting = None
            if self._supervisor is not None:
                await self._supervisor.stop()
                if self._supervisor.state == "stopped":
                    self._supervisor = None
            self._idle_state = "stopped"
            self._mark_disconnected()

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=False, error=NO_DELIVERY)

    async def get_chat_info(self, chat_id):
        return {}
