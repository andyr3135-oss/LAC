"""Run Textual keyboard navigation at an SSH-sized viewport."""
import unittest
from importlib.util import find_spec


@unittest.skipUnless(find_spec("textual"), "Textual is not installed")
class TerminalTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_menu_navigation_refresh_back_and_quit(self):
        from textual.widgets import DataTable, OptionList
        from tui.app import LinuxCenter

        app = LinuxCenter()
        async with app.run_test(size=(60, 18)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertTrue(app.query(DataTable))
            await pilot.press("m", "home", "down", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(app.current_module, "accounts")
            self.assertTrue(app.query(DataTable))
            await pilot.press("r")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertTrue(app.query(DataTable))
            await pilot.press("escape")
            self.assertTrue(app.query_one(OptionList).display)
            await pilot.press("escape")
            self.assertEqual(app.current_module, "dashboard")
            await app.workers.wait_for_complete()
            await pilot.press("q")
