"""Keyboard-driven terminal client using the same read-only collectors."""
import asyncio
import os
import re

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import DataTable, Footer, Header, OptionList, Static
from textual.widgets.option_list import Option

from core.modules import GUIDE, MODULES


# Remove terminal control characters from live data.
def plain(value):
    return Text(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value)), no_wrap=True)


class LinuxCenter(App):
    TITLE = "Linux Admin Center"
    BINDINGS = [
        ("m", "menu", "메뉴"),
        ("escape", "back", "뒤로"),
        ("r", "refresh", "새로 고침"),
        ("q", "quit", "종료"),
        ("tab", "focus_next", "다음 영역"),
    ]
    CSS = """
    Screen { background: #101318; color: #edf2f8; }
    Header, Footer { background: #14181e; color: #edf2f8; }
    #menu { display: none; height: 1fr; margin: 1 2; border: solid #3f4b5c; background: #191e26; }
    #menu:focus { border: solid #6ee7d0; }
    #view { height: 1fr; padding: 0 2; }
    .page-title { height: auto; margin-top: 1; color: #edf2f8; text-style: bold; }
    .description { height: auto; color: #aebccd; }
    .section { height: auto; margin-top: 1; color: #6ee7d0; text-style: bold; }
    .status { height: auto; color: #aebccd; }
    .status-warning { color: #ffe0a5; }
    .status-error { color: #ffc5d5; }
    DataTable { margin-bottom: 1; background: #191e26; color: #edf2f8; }
    DataTable > .datatable--header { background: #212832; color: #edf2f8; text-style: bold; }
    DataTable > .datatable--cursor { background: #213a38; color: #9aebd9; text-style: bold; }
    """

    current_module = "dashboard"
    selected_group = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield OptionList(
            *(Option(title, id=key) for key, (title, _, _) in MODULES.items() if key != "firewall"),
            id="menu",
        )
        yield VerticalScroll(id="view")
        yield Footer()

    def on_mount(self):
        self.action_refresh()

    def action_menu(self):
        self.query_one("#view").display = False
        menu = self.query_one(OptionList)
        menu.display = True
        menu.focus()

    def action_back(self):
        if self.query_one(OptionList).display:
            self.open_module("dashboard")
        elif self.current_module == "groups" and self.selected_group is not None:
            self.open_module("groups")
        else:
            self.action_menu()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        if event.option.id:
            self.open_module(event.option.id)

    def open_module(self, key):
        self.current_module = key
        self.selected_group = None
        self.query_one(OptionList).display = False
        self.query_one("#view").display = True
        self.action_refresh()

    def action_refresh(self):
        if not self.query_one(OptionList).display:
            self.load_module(self.current_module, self.selected_group)

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        if event.data_table.id == "group-list":
            self.selected_group = event.row_key.value
            self.action_refresh()

    @work(exclusive=True)
    async def load_module(self, key, selected_group):
        panel = self.query_one("#view", VerticalScroll)
        title, description, collect = MODULES[key]
        self.sub_title = title
        await panel.remove_children()
        await panel.mount(Static(title, classes="page-title"), Static(description, classes="description"))
        if collect is None:
            for label, explanation, commands in GUIDE:
                await panel.mount(Static(label, classes="section"), Static(explanation),
                                  Static(Text("\n".join(commands))))
        else:
            loading = Static("조회 중…", classes="status")
            await panel.mount(loading)
            options = {"selected": selected_group} if key == "groups" else {}
            tables = await asyncio.to_thread(collect, **options)
            await loading.remove()
            for item in tables:
                await panel.mount(Static(item.title, classes="section"))
                if item.state != "ok":
                    severity = {"error": "status-error", "denied": "status-error",
                                "unavailable": "status-warning", "timeout": "status-warning",
                                "missing": "status-warning", "limit": "status-warning"}.get(item.state, "")
                    await panel.mount(Static(item.message, classes=f"status {severity}"))
                    continue
                group_list = key == "groups" and selected_group is None
                grid = DataTable(cursor_type="row", id="group-list" if group_list else None)
                grid.add_columns(*item.columns)
                for row in item.rows:
                    grid.add_row(*(plain(value) for value in row), key=row[0] if group_list else None)
                grid.styles.height = min(len(item.rows) + 2, max(4, self.size.height // 2))
                await panel.mount(grid)
        if panel.display:
            panel.scroll_home(animate=False)
            if self.query("#group-list"):
                self.query_one("#group-list").focus()
            else:
                panel.focus()


def main():
    if os.geteuid() == 0:
        raise SystemExit("일반 사용자 계정에서 실행하세요.")
    LinuxCenter().run()


if __name__ == "__main__":
    main()
