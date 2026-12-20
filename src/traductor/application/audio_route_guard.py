"""Crash-safe OS default playback routing guard."""

from __future__ import annotations

from traductor.domain.models import CaptureSink, HeadsetProfile, RecoveryState
from traductor.domain.ports import ConfigStorePort, OsAudioRouterPort


class AudioRoutingError(RuntimeError):
    """Raised when OS audio routing cannot safely separate capture sink from headset output."""


class AudioRouteGuard:
    """Switches OS default audio to a silent capture sink and guarantees restoration."""

    def __init__(self, router: OsAudioRouterPort, config_store: ConfigStorePort) -> None:
        self._router = router
        self._store = config_store
        self._active = False

    @property
    def is_routing_active(self) -> bool:
        return self._active

    def recover_if_needed(self) -> bool:
        """Restore original default playback device if a previous session terminated uncleanly."""
        recovery = self._store.load_recovery_state()
        if recovery is None:
            return False

        target = recovery.previous_default_output_id or recovery.previous_default_output_name
        restored = False
        if target and self._router.supports_auto_routing():
            restored = self._router.set_default_output_device(target)
            if not restored and recovery.previous_default_output_name:
                restored = self._router.set_default_output_device(
                    recovery.previous_default_output_name
                )

        self._store.clear_recovery_state()
        self._active = False
        return restored

    def activate_silent_sink(self, headset: HeadsetProfile, sink: CaptureSink) -> None:
        """Persist current default output and switch OS default playback to the silent sink."""
        if sink.sink_output_id == headset.output_device_id:
            raise AudioRoutingError(
                "Capture sink cannot be the same endpoint as the selected headset output."
            )
        if (
            headset.system_output_device_id
            and sink.system_sink_output_id
            and headset.system_output_device_id == sink.system_sink_output_id
        ):
            raise AudioRoutingError(
                "Capture sink maps to the same OS audio device as the selected headset."
            )

        if not self._router.supports_auto_routing():
            return

        restore_id = (
            headset.system_output_device_id
            or self._router.get_default_output_device_id()
            or headset.output_device_name
        )
        restore_name = (
            headset.output_device_name
            or self._router.get_default_output_device_name()
            or restore_id
        )
        sink_target = sink.system_sink_output_id or sink.sink_output_name

        self._store.save_recovery_state(
            RecoveryState(
                previous_default_output_id=restore_id,
                previous_default_output_name=restore_name,
                active_sink_output_id=sink_target,
            )
        )

        switched = self._router.set_default_output_device(sink_target)
        if not switched and sink.sink_output_name != sink_target:
            switched = self._router.set_default_output_device(sink.sink_output_name)

        if not switched:
            self._store.clear_recovery_state()
            raise AudioRoutingError(
                f"Failed to switch system default output to '{sink.sink_output_name}'."
            )

        self._active = True

    def leave_silent_sink_if_stranded(self, headset: HeadsetProfile, sink: CaptureSink) -> bool:
        """Give the system's sound to the chosen output when it was left on the silent cable.

        With nobody listening to the cable, everything the system plays there is lost: a video
        gone back to its own sound is not heard. Only a virtual cable counts (a real device may
        be the user's own choice), and only while this app holds no route of its own.
        """
        if self._active or sink.mode != "virtual_cable" or not self._router.supports_auto_routing():
            return False
        if self._store.load_recovery_state() is not None:
            return False  # an unfinished route: giving it back is `recover_if_needed`'s
        default_id = self._router.get_default_output_device_id()
        default_name = self._router.get_default_output_device_name()
        on_cable = bool(sink.system_sink_output_id and default_id == sink.system_sink_output_id) or bool(
            default_name and default_name == sink.sink_output_name
        )
        if not on_cable:
            return False
        if headset.system_output_device_id and self._router.set_default_output_device(
            headset.system_output_device_id
        ):
            return True
        return self._router.set_default_output_device(headset.output_device_name)

    def give_system_sound_to(self, headset: HeadsetProfile) -> bool:
        """Make the output chosen by hand the system's default too.

        The browser plays a video's own sound on the system's default output, so an output
        chosen only for our voice left that sound where it was. While the system's sound is on
        the silent sink (a route of this app), only where it goes back to changes.
        """
        if not self._router.supports_auto_routing():
            return False
        target = headset.system_output_device_id or headset.output_device_name
        if not target:
            return False

        recovery = self._store.load_recovery_state()
        if recovery is not None:
            self._store.save_recovery_state(
                RecoveryState(
                    previous_default_output_id=target,
                    previous_default_output_name=headset.output_device_name or target,
                    active_sink_output_id=recovery.active_sink_output_id,
                )
            )
            return True

        if headset.system_output_device_id:
            if self._router.get_default_output_device_id() == headset.system_output_device_id:
                return True
            if self._router.set_default_output_device(headset.system_output_device_id):
                return True
        if self._router.get_default_output_device_name() == headset.output_device_name:
            return True
        return self._router.set_default_output_device(headset.output_device_name)

    def restore_previous_output(self) -> bool:
        """Restore the user's headset as the OS default playback device."""
        recovery = self._store.load_recovery_state()
        self._active = False
        if recovery is None:
            return False

        restored = False
        if self._router.supports_auto_routing():
            if recovery.previous_default_output_id:
                restored = self._router.set_default_output_device(
                    recovery.previous_default_output_id
                )
            if not restored and recovery.previous_default_output_name:
                restored = self._router.set_default_output_device(
                    recovery.previous_default_output_name
                )

        self._store.clear_recovery_state()
        return restored
