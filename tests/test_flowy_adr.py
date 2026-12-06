import unittest

from tests.helpers import git_repo, run, write


class FlowyAdrTest(unittest.TestCase):
    def setUp(self):
        self.tmp = git_repo()
        self.repo = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_dir_none_when_no_adr_folder(self):
        rc, out = run("flowy-adr", "dir", cwd=self.repo)
        self.assertEqual((rc, out), (1, ["none in repo"]))

    def test_list_reads_the_three_status_formats(self):
        write(self.repo, "docs/adr/0001-use-postgres.md", "# 1. Use Postgres\n\n## Status\n\nAccepted\n")
        write(self.repo, "docs/adr/0002-old.md", "---\nstatus: superseded\n---\n# 2. Old\n")
        write(self.repo, "docs/adr/0003-outbox.md", "# 3. Outbox\n\n* Status: proposed\n")
        rc, out = run("flowy-adr", "list", cwd=self.repo)
        self.assertEqual(rc, 0)
        self.assertEqual(out, ["0001 | accepted | 1. Use Postgres | docs/adr/0001-use-postgres.md"])
        rc, out = run("flowy-adr", "list", "--all", cwd=self.repo)
        self.assertEqual([line.split(" | ")[1] for line in out], ["accepted", "superseded", "proposed"])

    def test_skips_template_files_only(self):
        for name in ("0000-template", "adr-template", "template", "README"):
            write(self.repo, f"docs/adr/{name}.md", "# x\n")
        write(self.repo, "docs/adr/0001-template-engine.md", "# 1. Template engine\nStatus: Accepted\n")
        rc, out = run("flowy-adr", "list", "--all", cwd=self.repo)
        self.assertEqual(out, ["0001 | accepted | 1. Template engine | docs/adr/0001-template-engine.md"])

    def test_next_keeps_the_padding(self):
        write(self.repo, "docs/decisions/007-a.md", "# a\n")
        write(self.repo, "docs/decisions/012-b.md", "# b\n")
        self.assertEqual(run("flowy-adr", "next", cwd=self.repo), (0, ["013"]))
        self.assertEqual(run("flowy-adr", "dir", cwd=self.repo), (0, ["docs/decisions"]))


if __name__ == "__main__":
    unittest.main()
