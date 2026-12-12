import threading
import unittest
from unittest.mock import Mock, patch

from i2rt.motor_drivers.dm_driver import DMChainCanInterface


class ShutdownTests(unittest.TestCase):
    def make_chain(self) -> DMChainCanInterface:
        chain = DMChainCanInterface.__new__(DMChainCanInterface)
        chain.running = True
        chain.start_thread_flag = False
        chain.state = []
        chain._control_thread = None
        chain._close_lock = threading.Lock()
        chain._closed = False
        chain.motor_list = [(1, "DM4340"), (2, "DM4340")]
        chain.motor_interface = Mock()
        return chain

    def test_waits_for_inflight_command_before_disable_and_bus_close(self) -> None:
        chain = self.make_chain()
        entered = threading.Event()
        release = threading.Event()
        closing = threading.Event()
        events = []
        errors = []

        def control() -> None:
            entered.set()
            if not release.wait(1):
                errors.append("Command was not released")
            events.append("command_finished")

        def close() -> None:
            closing.set()
            try:
                chain.close()
            except Exception as error:
                errors.append(error)

        chain._set_torques_and_update_state = control
        chain.motor_interface.motor_off.side_effect = events.append
        chain.motor_interface.close.side_effect = lambda: events.append("bus_closed")
        with patch("i2rt.motor_drivers.dm_driver.time.sleep"):
            chain.start_thread()
        self.assertTrue(entered.wait(1))
        closer = threading.Thread(target=close)
        closer.start()
        try:
            self.assertTrue(closing.wait(1))
            chain.motor_interface.close.assert_not_called()
            chain.motor_interface.motor_off.assert_not_called()
        finally:
            release.set()
            closer.join(timeout=3)
            chain._control_thread.join(timeout=3)
        self.assertFalse(closer.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(events, ["command_finished", 1, 2, "bus_closed"])

    def test_stuck_control_thread_keeps_bus_open_and_reports_failure(self) -> None:
        chain = self.make_chain()
        chain._control_thread = Mock()
        chain._control_thread.is_alive.return_value = True
        with self.assertRaisesRegex(RuntimeError, "did not stop"):
            chain.close()
        chain._control_thread.join.assert_called_once_with(timeout=2.0)
        chain.motor_interface.motor_off.assert_not_called()
        chain.motor_interface.close.assert_not_called()

    def test_disable_failure_attempts_remaining_motors_and_reports_failure(self) -> None:
        chain = self.make_chain()
        chain.motor_interface.motor_off.side_effect = [RuntimeError("no reply"), None]
        with self.assertLogs(level="ERROR"), self.assertRaisesRegex(RuntimeError, "torque-off is unconfirmed"):
            chain.close()
        self.assertEqual(chain.motor_interface.motor_off.call_count, 2)
        chain.motor_interface.close.assert_called_once()

    def test_close_without_control_thread_is_idempotent(self) -> None:
        chain = self.make_chain()
        chain.close()
        chain.close()
        self.assertFalse(chain.running)
        self.assertEqual(chain.motor_interface.motor_off.call_count, 2)
        chain.motor_interface.close.assert_called_once()

    def test_close_from_control_thread_refuses_to_close_bus(self) -> None:
        chain = self.make_chain()
        chain._control_thread = threading.current_thread()
        with self.assertRaisesRegex(RuntimeError, "from its control thread"):
            chain.close()
        chain.motor_interface.close.assert_not_called()
