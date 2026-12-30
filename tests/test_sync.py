"""Offline regression checks for platform-specific Git updates."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
import maintenance as ops


class BranchTests(unittest.TestCase):
    def test_official_branch_only(self):
        with patch.object(ops, 'repository', return_value='lxt20070420/FrameLive'), \
             patch.object(ops, 'git', side_effect=['', '0 1', '', '']) as git, \
             patch.object(ops, 'run') as run:
            ops.sync('pull', lambda _: None)
            run.assert_not_called()
            self.assertEqual(git.call_args_list, [
                call('fetch','--no-tags','origin','refs/heads/main:refs/remotes/origin/main',timeout=300),
                call('rev-list','--left-right','--count','HEAD...origin/main'),
                call('status','--porcelain','--untracked-files=normal'),
                call('merge','--ff-only','--no-overwrite-ignore','origin/main'),
            ])

    def test_wrong_branch(self):
        with patch.object(ops, 'ROOT') as root, patch.object(ops, 'git', return_value='mac') as git:
            (root/'.git').exists.return_value = True
            with self.assertRaisesRegex(RuntimeError, '仅同步 main'):
                ops.fetch()
            git.assert_called_once_with('branch','--show-current')

    def test_other_public_repo_rejected(self):
        with patch.object(ops, 'repository', return_value='other/FrameLive'), \
             patch.object(ops, 'run', return_value='{"private":false,"full_name":"other/FrameLive"}'), \
             patch.object(ops, 'git') as git:
            with self.assertRaises(RuntimeError):
                ops.fetch()
            git.assert_not_called()
