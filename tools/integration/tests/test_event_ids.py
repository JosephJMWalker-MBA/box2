"""Exercise semantic failures without FFmpeg or wall-clock sleeps."""
import contextlib
import io
import unittest
from tools.integration.clock.coverage_probe import coverage, identify


class EventIDs(unittest.TestCase):
    def test_each_link_required_even_when_paired_verdict_passes(self):
        times = [2,4,6]
        sync = dict(audio_times=times,video_times=times,fixed=times,verdict="PASS")
        rows = [(0,"tone",i) for i in range(3)]
        rows += [(0,"draw",i*2+.02,1,0) for i in range(3)]
        rows += [(0,"sent",i*10,1) for i in times]
        def verdict(trace,**kwargs):
            with contextlib.redirect_stdout(io.StringIO()):
                return coverage(dict(trace=trace,output=dict(sync=dict(sync,**kwargs))),2)
        self.assertTrue(verdict(rows))
        for i in range(len(rows)):
            self.assertFalse(verdict(rows[:i]+rows[i+1:]))
        for k in ("audio_times","video_times","fixed"):
            self.assertFalse(verdict(rows,**{k:[2,6]}))
        self.assertFalse(verdict(rows,verdict="INCONCLUSIVE"))
        for bad in ([2,2.05],[2.9]):
            with self.assertRaises(ValueError):
                identify(bad,2)
