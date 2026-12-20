"""Read-only diagnostics. No gate decisions, state changes or room inputs."""


class Quality:
    """One sample per actual acquisition, no camera I/O or saved media."""
    def __init__(self):
        self.previous = None
        self.last = self.crop = self.shape = None
        self.fresh = self.repeated = 0

    def see(self, frame, seq, fresh):
        self.crop = None
        self.shape = list(reversed(frame.shape[:2])) if frame is not None and fresh else None
        if self.shape is None or seq is None:
            return False
        if seq == self.last:
            self.repeated += 1
            return False
        self.fresh += 1
        self.last = seq
        return True

    def report(self, now, snap, visible):
        rate = None
        if self.shape and self.previous and self.last is not None:
            t, seq = self.previous
            if now > t and self.last >= seq:
                rate = round((self.last - seq) / (now - t), 2)
        self.previous = (now, self.last) if self.shape and self.last is not None else None
        lag = None
        if visible and 0 < snap.last_speech_mono <= snap.updated_mono <= now:
            lag = round(1000 * (snap.updated_mono - snap.last_speech_mono))
        return dict(input_px=self.shape, crop_px=self.crop if self.shape else None, decode_fps=rate,
                    fresh_renders=self.fresh, repeated_renders=self.repeated,
                    caption_result_ms=lag, caption_final=snap.is_final if lag is not None else None)
