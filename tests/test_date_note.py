from datetime import date

from selfbrowse import prompts


def test_date_note_gives_today_with_the_year():
    note = prompts.date_note()
    assert date.today().isoformat() in note
    assert note.startswith("\n- ")


def test_date_is_read_at_call_time(monkeypatch):
    class Later(date):
        @classmethod
        def today(cls):
            return cls(2031, 1, 2)

    monkeypatch.setattr(prompts, "date", Later)
    assert "2031-01-02" in prompts.date_note()
