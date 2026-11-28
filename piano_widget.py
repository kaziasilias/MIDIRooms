# -*- coding: utf-8 -*-
"""Custom widget: πιάνο δύο οκτάβων (δεν γίνεται σε .ui, τα πλήκτρα τοποθετούνται με απόλυτες θέσεις)."""
from PyQt5 import QtCore, QtWidgets


class PianoWidget(QtWidgets.QWidget):
    """
    A two-octave piano: properly overlapped black keys above white keys.
    - No labels on keys
    - Only local key presses highlight (remote notes do NOT)
    - Calls a provided send_midi(note, velocity) callback
    """
    WHITE_ORDER = [0, 2, 4, 5, 7, 9, 11]          # C D E F G A B
    BLACK_MAP   = {0:1, 1:3, 3:6, 4:8, 5:10}      # which white-index has a black key after it (no sharps after E/B)

    def __init__(self, parent=None, start_note=60, white_keys=21, on_send_midi=None):
        super().__init__(parent)
        self.start_note = start_note          # C4 by default
        self.white_keys = white_keys          # 14 white keys = two octaves
        self.on_send_midi = on_send_midi      # callback(room.send_midi)

        # key geometry
        self.WHITE_W, self.WHITE_H = 32, 150
        self.BLACK_W, self.BLACK_H = 20, 95
        self.setFixedSize(self.white_keys * self.WHITE_W, self.WHITE_H)

        # containers
        self.white_btns = {}   # note -> QPushButton
        self.black_btns = {}   # note -> QPushButton
        self._active = set()   # (channel, note) που κρατιούνται αυτή τη στιγμή (από MIDI συσκευές/αρχεία)

        # No layout: absolute positioning to overlap blacks over whites
        # ---- place white keys ----
        for i in range(self.white_keys):
            octave   = i // 7
            w_index  = i % 7
            midi     = self.start_note + self.WHITE_ORDER[w_index] + 12 * octave

            btn = QtWidgets.QPushButton("", self)
            btn.setGeometry(i * self.WHITE_W, 0, self.WHITE_W, self.WHITE_H)
            btn.setFocusPolicy(QtCore.Qt.NoFocus)
            btn.setStyleSheet("background:#fff; border:1px solid #000;")
            btn.pressed.connect(lambda n=midi: self._local_press(n))
            btn.released.connect(lambda n=midi: self._local_release(n))
            self.white_btns[midi] = btn

        # ---- place black keys (between whites, except after E/B) ----
        for i in range(self.white_keys):
            w_index = i % 7
            if w_index in self.BLACK_MAP:
                octave = i // 7
                midi   = self.start_note + self.BLACK_MAP[w_index] + 12 * octave

                # center black over gap between white i and i+1
                x = i * self.WHITE_W + (self.WHITE_W - self.BLACK_W // 2)
                btn = QtWidgets.QPushButton("", self)
                btn.setGeometry(x, 0, self.BLACK_W, self.BLACK_H)
                btn.raise_()
                btn.setFocusPolicy(QtCore.Qt.NoFocus)
                btn.setStyleSheet("background:#000; border:1px solid #333;")
                btn.pressed.connect(lambda n=midi: self._local_press(n))
                btn.released.connect(lambda n=midi: self._local_release(n))
                self.black_btns[midi] = btn

    # ---- local press/release: send MIDI + highlight locally only ----
    def _local_press(self, note):
        if callable(self.on_send_midi):
            self.on_send_midi(note, 100)
        self._highlight(note, True)

    def _local_release(self, note):
        if callable(self.on_send_midi):
            self.on_send_midi(note, 0)
        self._highlight(note, False)

    def note_event(self, channel, note, on):
        """Ανάβει/σβήνει ένα πλήκτρο με βάση τα ΕΝΕΡΓΑ (κανάλι, νότα): το πλήκτρο μένει αναμμένο
        όσο κρατιέται σε οποιοδήποτε κανάλι και σβήνει όταν δεν κρατιέται πουθενά."""
        if note is None:
            return
        if on:
            self._active.add((channel, note))
        else:
            self._active.discard((channel, note))
        self._highlight(note, any(n == note for (_, n) in self._active))

    def clear_channel(self, channel):
        """All Notes Off / All Sound Off ενός καναλιού (CC 123 / 120)."""
        for (ch, n) in [x for x in self._active if x[0] == channel]:
            self._active.discard((ch, n))
            self._highlight(n, any(nn == n for (_, nn) in self._active))

    def clear_all(self):
        """Σβήνει όλα τα πλήκτρα (Leave, Mute, κλείσιμο)."""
        notes = {n for (_, n) in self._active}
        self._active.clear()
        for n in notes:
            self._highlight(n, False)

    def _highlight(self, note, on):
        # set color back based on key type
        if note in self.white_btns:
            btn = self.white_btns[note]
            if on:
                btn.setStyleSheet("background: #ffea75; border:2px solid #d9a400;")  # yellow
            else:
                btn.setStyleSheet("background:#fff; border:1px solid #000;")
        elif note in self.black_btns:
            btn = self.black_btns[note]
            if on:
                btn.setStyleSheet("background: #555; border:2px solid #333;")        # lighter when pressed
            else:
                btn.setStyleSheet("background:#000; border:1px solid #333;")
