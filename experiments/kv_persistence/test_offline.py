"""Portable regression checks; no Windows APIs, real model or private chats."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main, mock
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import haven_kv as h

class CacheTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.d=Path(self.tmp.name); (self.d/'cache').mkdir()
    def fake_request(self, port, path, body=None, timeout=3):
        if path=='/slots': return [{'id':0,'is_processing':False}]
        if path=='/slots/0?action=save':
            (self.d/'cache/pending.bin').write_bytes(b'synthetic')
            return {'id_slot':0,'n_saved':5,'n_written':9}
        raise AssertionError(path)
    def test_commit_and_consume(self):
        with mock.patch.object(h,'request',side_effect=self.fake_request):
            h.save_cache(self.d,123,'test')
        self.assertEqual(h.validate_cache(self.d,'test')['tokens'],5)
        h.invalidate(self.d)
        self.assertIsNone(h.validate_cache(self.d,'test'))
    def test_same_size_corruption(self):
        with mock.patch.object(h,'request',side_effect=self.fake_request):
            h.save_cache(self.d,123,'test')
        (self.d/'cache/slot.bin').write_bytes(b'corrupted')
        with self.assertRaises(RuntimeError): h.validate_cache(self.d,'test')
    def test_fingerprint_mismatch(self):
        with mock.patch.object(h,'request',side_effect=self.fake_request):
            h.save_cache(self.d,123,'test')
        with self.assertRaises(RuntimeError): h.validate_cache(self.d,'wrong')
    def test_partial_file_no_commit(self):
        (self.d/'cache/pending.bin').write_bytes(b'partial')
        self.assertIsNone(h.validate_cache(self.d,'test'))
    def test_busy_no_write(self):
        with mock.patch.object(h,'request',return_value=[{'id':0,'is_processing':True}]) as r:
            h.save_cache(self.d,123,'test')
        self.assertEqual(r.call_count,1)
        self.assertFalse((self.d/'cache/commit.json').exists())
    def test_invalidated_on_write_failure(self):
        with mock.patch.object(h,'request',side_effect=self.fake_request):
            h.save_cache(self.d,123,'test')
        with mock.patch.object(h,'request',side_effect=OSError):
            with self.assertRaises(OSError): h.save_cache(self.d,123,'test')
        self.assertIsNone(h.validate_cache(self.d,'test'))
    def test_disabled_no_save_or_restore(self):
        (self.d/'cache-disabled').touch()
        with mock.patch.object(h,'request') as r: h.save_cache(self.d,123,'test')
        r.assert_not_called(); self.assertIsNone(h.validate_cache(self.d,'test'))
    def test_mismatched_size_no_commit(self):
        def wrong(*args,**kwargs):
            r=self.fake_request(*args,**kwargs)
            if isinstance(r,dict): r['n_written']=1
            return r
        with mock.patch.object(h,'request',side_effect=wrong):
            with self.assertRaises(RuntimeError): h.save_cache(self.d,123,'test')
        self.assertIsNone(h.validate_cache(self.d,'test'))

class ShutdownTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.d=Path(self.tmp.name); self.g=mock.Mock(); self.k=mock.Mock()
        self.g.poll.return_value=None
        self.k.WaitForSingleObject.return_value=258
    def test_explicit_stop(self):
        (self.d/'shutdown-request').touch()
        self.assertEqual(h.wait_live(self.d,self.g,self.k,1),'explicit_stop')
        self.g.wait.assert_not_called()
    def test_launcher_exit(self):
        self.k.WaitForSingleObject.return_value=0
        self.assertEqual(h.wait_live(self.d,self.g,self.k,1),'launcher_exited')
    def test_wait_failure(self):
        self.k.WaitForSingleObject.return_value=0xffffffff
        with self.assertRaises(RuntimeError): h.wait_live(self.d,self.g,self.k,1)
    def test_gateway_exit(self):
        self.g.poll.return_value=0
        self.assertEqual(h.wait_live(self.d,self.g,self.k,1),'gateway_exited')
    def test_live_poll_not_inference_timeout(self):
        self.g.poll.side_effect=[None, None, 0]
        self.g.wait.side_effect=h.subprocess.TimeoutExpired('gateway',.25)
        self.assertEqual(h.wait_live(self.d,self.g,self.k,1),'gateway_exited')
        self.assertEqual(self.g.wait.call_count,2)

if __name__=='__main__': main()
