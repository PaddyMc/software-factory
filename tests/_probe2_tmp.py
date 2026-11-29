"""A temporary probe: refresh must ignore the promotion PR. Deleted before landing."""
import test_promote as P

from factory.cli import main
from factory.db import open_db

board = P.board


def test_probe_status_refresh_ignores_the_promotion_pr(board, home, fake_gh, capsys):
    P._promote_by_hand(board, fake_gh)
    try:
        main(["promote"])
    except SystemExit as e:
        print("promote not implemented yet:", e)
    rows = {r["id"]: (r["status"], r["pr_url"]) for r in open_db(home).tasks()}
    print("rows before:", rows)
    print("status rc:", main(["status", "--refresh"]))
    print(capsys.readouterr().out[-800:])
    after = {r["id"]: (r["status"], r["pr_url"]) for r in open_db(home).tasks()}
    print("rows after :", after)
    print("unchanged:", rows == after)