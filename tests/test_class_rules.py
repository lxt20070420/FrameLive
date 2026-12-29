"""Offline checks for per-model class settings and preview coordinates."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from coordinates import Publisher
from detector import BODY, HEAD, ITEM, Box, is_head, target_point, visible_boxes
from model_catalog import ClassRule, Selection, Spec, selection


class ClassRulesTest(unittest.TestCase):
    spec = Spec('example.onnx', (320,320), ('body','head','tool'), False, True, ())
    size = (1920,1080)

    def restore(self, record):
        return selection(self.spec, {'modelClasses':{self.spec.file:record}})

    def test_legacy_priority_and_invalid_settings(self):
        record = dict(names=list(self.spec.names), roles=[1,3,0], priority=[2,1,1])
        choice = self.restore(record)
        self.assertEqual(choice.priority, (1,))
        self.assertEqual(choice.rules[0], ClassRule(True,BODY))
        self.assertEqual(choice.rules[1], ClassRule(True,HEAD,True))
        self.assertEqual(choice.rules[2], ClassRule(False,ITEM))
        record = choice.record()
        record['rules'][1]['dx'] = '10'
        self.assertFalse(self.restore(record).fields()['hasTargets'])
        record['names'].reverse()
        self.assertFalse(self.restore(record).priority)

    def test_independent_controls(self):
        choice = Selection(self.spec, (ClassRule(False,BODY,True,7,-6),
                                       ClassRule(True,HEAD,False),
                                       ClassRule(True,ITEM,True,-4,9)), (2,0))
        self.assertEqual(self.restore(json.loads(json.dumps(choice.record()))), choice)
        boxes = [Box(940,510,981,570,90,k) for k in choice.labels()]
        self.assertEqual(visible_boxes(boxes), boxes[1:])
        self.assertEqual([is_head(b.kind) for b in boxes], [False,True,False])
        self.assertEqual([b.kind.priority for b in boxes], [1,None,0])
        self.assertEqual([target_point(b,self.size) for b in boxes],
                         [(967.5,534),None,(956.5,549)])
        with patch('coordinates.socket.socket') as socket:
            publisher = Publisher()
            publisher.send('frame', self.size, boxes, (100,200), (3,-2))
            packet = json.loads(socket.return_value.sendto.call_args.args[0])
        self.assertEqual(len(packet['heads']), 2)
        self.assertEqual(packet['heads'][0], dict(x=967.5,y=534,confidence=90,
                                                   screen_x=1070.5,screen_y=732))

    def test_edges_and_disabled_categories(self):
        choice = Selection(self.spec, (ClassRule(True,BODY,True,-10,0),
                                       ClassRule(False,HEAD,False),
                                       ClassRule(True,ITEM,False)))
        body,head,item = choice.labels()
        self.assertFalse(head)
        self.assertTrue(choice.fields()['hasTargets'])
        self.assertFalse(choice.fields()['hasHeads'])
        self.assertIsNone(target_point(Box(0,0,10,10,95,body),self.size))
        self.assertIsNone(target_point(Box(0,0,10,10,95,item),self.size))
        self.assertEqual(target_point(Box(0,0,20,10,95,body),self.size),(0,5))

    def test_enter_only_commits_the_current_offset(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from model_panel import Classes

        app = QApplication.instance() or QApplication([])
        choice = Selection(self.spec, (ClassRule(True,BODY,True),
                                       ClassRule(True,HEAD,True),
                                       ClassRule(True,ITEM)), (1,0))
        dialog = Classes(None,choice)
        dialog.show()
        try:
            field = dialog.rows[0][3]
            field.setFocus()
            field.selectAll()
            app.processEvents()
            QTest.keyClicks(field,'-8')
            QTest.keyClick(field,Qt.Key_Return)
            self.assertTrue(dialog.isVisible())
            self.assertEqual(dialog.result_choice.rules[0].dx,-8)
            self.assertEqual(dialog.result_choice.priority,choice.priority)
        finally:
            dialog.close()


if __name__ == '__main__':
    unittest.main()
