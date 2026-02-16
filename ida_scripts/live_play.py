import time
import ida_kernwin
import ida_name
import ida_idaapi
import ida_graph

BADADDR = ida_idaapi.BADADDR

class IdaFramePlayer:
    def __init__(self, fps=30.0, start=0, end=None, name_fmt="frame_{:06d}", auto_fit=True):
        self.fps = float(fps)
        self.name_fmt = name_fmt
        self.i = int(start)
        self.start_frame = int(start)
        self.start_time = 0.0
        self.end = end
        self.timer = None
        self.running = False
        self.auto_fit = auto_fit
        self._recalc_period()
        self.frame_cache = {}
        self.cached_widget = None

        self.hk = []

    def _recalc_period(self):
        self.period_ms = max(1, int(round(1000.0 / max(0.1, self.fps))))

    def _ea_for(self, idx: int):
        if idx in self.frame_cache:
            return self.frame_cache[idx]
        
        name = self.name_fmt.format(idx)
        ea = ida_name.get_name_ea(BADADDR, name)
        return ea

    def _jump_to(self, idx: int) -> bool:
        ea = self._ea_for(idx)
        if ea == BADADDR:
            return False
        ida_kernwin.jumpto(ea)
        
        if self.auto_fit:
            widget = self.cached_widget or ida_kernwin.get_current_widget()
            if widget:
                try:
                    ida_graph.viewer_fit_window(widget)
                except:
                    pass
        
        return True

    def _tick(self):
        if not self.running:
            return -1

        elapsed = time.perf_counter() - self.start_time
        target_frame = self.start_frame + int(elapsed * self.fps)
        
        if target_frame != self.i:
            if self.end is not None and target_frame > self.end:
                print(f"[IDAPlayer] reached end frame {self.end}")
                self.stop()
                return -1
            
            self.i = target_frame
            
            if not self._jump_to(self.i):
                print(f"[IDAPlayer] reached last available frame {self.i-1}")
                self.stop()
                return -1

        return self.period_ms

    def _detect_frame_count(self):
        """Auto-detect total number of frames."""
        if self.end is not None:
            return
        
        print("[IDAPlayer] Auto-detecting frame count...")
        
        i = 0
        while i < 1000000:
            name = self.name_fmt.format(i)
            ea = ida_name.get_name_ea(BADADDR, name)
            if ea == BADADDR:
                self.end = i - 1
                print(f"[IDAPlayer] auto-detected {i} frames (0-{self.end})")
                return
            i += 1
        
        print("[IDAPlayer] WARNING: Reached limit (1M frames)")
        self.end = 999999
    
    def _cache_frames(self):
        """Pre-cache all frame addresses for faster playback."""
        if self.end is None:
            print("[IDAPlayer] WARNING: Cannot cache frames without knowing end frame")
            return
        
        print(f"[IDAPlayer] Caching {self.end + 1} frame addresses...")
        for i in range(0, self.end + 1):
            name = self.name_fmt.format(i)
            ea = ida_name.get_name_ea(BADADDR, name)
            if ea != BADADDR:
                self.frame_cache[i] = ea
            else:
                print(f"[IDAPlayer] WARNING: Frame {i} not found during caching")
                break
        
        print(f"[IDAPlayer] Cached {len(self.frame_cache)} frames")
    
    def start(self):
        if self.running:
            return
        if not self._jump_to(self.i):
            raise RuntimeError(f"Can't find {self.name_fmt.format(self.i)}")
        
        self._detect_frame_count()
        
        if len(self.frame_cache) == 0:
            self._cache_frames()
        
        self.cached_widget = ida_kernwin.get_current_widget()
        
        self.running = True
        self.start_time = time.perf_counter()
        self.start_frame = self.i
        self.timer = ida_kernwin.register_timer(self.period_ms, lambda: self._tick())
        self._install_hotkeys()
        total_info = f", {self.end + 1} total frames" if self.end is not None else ""
        print(f"[IDAPlayer] started at frame {self.i}, fps={self.fps}{total_info}")

    def pause(self):
        if not self.running:
            return
        self.running = False
        if self.timer is not None:
            ida_kernwin.unregister_timer(self.timer)
            self.timer = None
        print("[IDAPlayer] paused")

    def resume(self):
        if self.running:
            return
        self.running = True
        self.start_time = time.perf_counter()
        self.start_frame = self.i
        self._recalc_period()
        self.timer = ida_kernwin.register_timer(self.period_ms, lambda: self._tick())
        print(f"[IDAPlayer] resumed, fps={self.fps}")

    def stop(self):
        self.running = False
        if self.timer is not None:
            ida_kernwin.unregister_timer(self.timer)
            self.timer = None
        self._remove_hotkeys()
        print("[IDAPlayer] stopped")

    def set_fps(self, fps: float):
        self.fps = float(max(0.1, fps))
        self._recalc_period()
        if self.running:
            # restart timer with new period
            if self.timer is not None:
                ida_kernwin.unregister_timer(self.timer)
            self.timer = ida_kernwin.register_timer(self.period_ms, lambda: self._tick())
        print(f"[IDAPlayer] fps={self.fps}")

    def set_auto_fit(self, enable: bool):
        self.auto_fit = bool(enable)
        status = "enabled" if self.auto_fit else "disabled"
        print(f"[IDAPlayer] auto-fit {status}")

    def step(self, delta: int):
        self.i = max(0, self.i + int(delta))
        if not self._jump_to(self.i):
            self.i = max(0, self.i - int(delta))
        print(f"[IDAPlayer] frame={self.i}")
    
    def goto_frame(self, frame_num: int):
        was_running = self.running
        if was_running:
            self.pause()
        
        frame_num = int(frame_num)
        if frame_num < 0:
            frame_num = 0
        if self.end is not None and frame_num > self.end:
            frame_num = self.end
        
        if self._jump_to(frame_num):
            self.i = frame_num
            print(f"[IDAPlayer] jumped to frame {self.i}")
            if was_running:
                self.resume()
        else:
            print(f"[IDAPlayer] ERROR: Can't find frame {frame_num}")
            if was_running:
                self.resume()
    
    def reset(self):
        self.goto_frame(0)

    def toggle(self):
        if self.running:
            self.pause()
        else:
            self.resume()

    def _add_hotkey(self, key, fn):
        h = ida_kernwin.add_hotkey(key, fn)
        if h:
            self.hk.append(h)

    def _install_hotkeys(self):
        self._add_hotkey("Space", lambda: self.toggle())
        self._add_hotkey("Esc", lambda: self.stop())
        self._add_hotkey("Right", lambda: self.step(+1))
        self._add_hotkey("Left", lambda: self.step(-1))
        self._add_hotkey("Up", lambda: self.set_fps(self.fps + 5))
        self._add_hotkey("Down", lambda: self.set_fps(max(1, self.fps - 5)))
        self._add_hotkey("Home", lambda: self.reset())

    def _remove_hotkeys(self):
        for h in self.hk:
            try:
                ida_kernwin.del_hotkey(h)
            except Exception:
                pass
        self.hk = []

player = IdaFramePlayer(
    fps=30.0,
    start=0,
    end=None,
    name_fmt="frame_{:06d}",
    auto_fit=False
)

if player._jump_to(player.i):
    player._detect_frame_count()
    player._cache_frames()
    player._install_hotkeys()
    total_info = f", {player.end + 1} total frames" if player.end is not None else ""
    print(f"[IDAPlayer] Ready at frame {player.i}, fps={player.fps}{total_info}")
    print("[IDAPlayer] SPACE=play/pause, ESC=stop, Arrows=step/speed, HOME=reset")
    print("[IDAPlayer] Console commands:")
    print("[IDAPlayer]   player.set_auto_fit(False) - disable auto-fit for better performance")
    print("[IDAPlayer]   player.goto_frame(N)       - jump to specific frame")
else:
    print(f"[IDAPlayer] ERROR: Can't find {player.name_fmt.format(player.i)}")
