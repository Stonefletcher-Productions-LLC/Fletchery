"""The node worker's scheduled task (2026-11-29): installable without administrator rights, no 72-hour run limit, and
started again if it stops. Both build machines' workers had stopped calling in and a package build waited 14 hours.
No agents, network or Task Scheduler."""
import unittest
import xml.etree.ElementTree as ET

import node_worker

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


class TaskXmlTests(unittest.TestCase):
    def setUp(self):
        xml = node_worker.task_xml(r"C:\Py & Co\pythonw.exe", r"E:\node\node_worker.py", r"E:\node\node.json",
                                   r"SF-NODE-01\stone", "2026-11-29T11:00:00")
        self.root = ET.fromstring(xml.split("\n", 1)[1])   # ElementTree refuses the UTF-16 declaration on a str

    def text(self, path):
        return self.root.find(path, NS).text

    def test_logon_trigger_is_for_this_user_only(self):
        # A logon trigger without a user is "any user" and needs administrator rights: that install failed
        self.assertEqual(self.text("t:Triggers/t:LogonTrigger/t:UserId"), r"SF-NODE-01\stone")
        self.assertEqual(self.text("t:Principals/t:Principal/t:RunLevel"), "LeastPrivilege")

    def test_runs_for_good_and_comes_back(self):
        self.assertEqual(self.text("t:Settings/t:ExecutionTimeLimit"), "PT0S")   # schtasks' default is PT72H
        self.assertEqual(self.text("t:Settings/t:MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(self.text("t:Triggers/t:TimeTrigger/t:Repetition/t:Interval"),
                         f"PT{node_worker.TASK_RECHECK_MINUTES}M")
        self.assertEqual(self.text("t:Settings/t:Priority"), "7")

    def test_command_line_is_escaped_and_quoted(self):
        self.assertEqual(self.text("t:Actions/t:Exec/t:Command"), r"C:\Py & Co\pythonw.exe")
        self.assertEqual(self.text("t:Actions/t:Exec/t:Arguments"),
                         r'"E:\node\node_worker.py" run --config "E:\node\node.json"')


if __name__ == "__main__":
    unittest.main()
