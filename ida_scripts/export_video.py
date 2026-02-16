import os
import time
import subprocess
import ida_kernwin
import ida_name
import ida_idaapi
import ida_graph

try:
    from PIL import ImageGrab
except ImportError:
    print("[ExportVideo] ERROR: PIL/Pillow not found. Install with: pip install pillow")
    raise

BADADDR = ida_idaapi.BADADDR


class VideoExporter:
    def __init__(self, 
                 name_fmt="frame_{:06d}",
                 output_dir="video_export",
                 fps=30,
                 start=0,
                 end=None,
                 auto_fit=True,
                 video_filename="output.mp4",
                 skip_existing=True):
        """
        Args:
            name_fmt: Format string for frame names in IDA
            output_dir: Directory to save screenshots
            fps: Target FPS for output video
            start: First frame number
            end: Last frame number (None = auto-detect)
            auto_fit: Fit graph to window before capturing
            video_filename: Output video filename
            skip_existing: Skip frames that already exist on disk
        """
        self.name_fmt = name_fmt
        self.output_dir = output_dir
        self.fps = fps
        self.start = start
        self.end = end
        self.auto_fit = auto_fit
        self.video_filename = video_filename
        self.skip_existing = skip_existing
        self.frame_cache = {}
        
    def _ea_for(self, idx: int):
        """Get effective address for frame."""
        if idx in self.frame_cache:
            return self.frame_cache[idx]
        
        name = self.name_fmt.format(idx)
        ea = ida_name.get_name_ea(BADADDR, name)
        if ea != BADADDR:
            self.frame_cache[idx] = ea
        return ea
    
    def _jump_to(self, idx: int) -> bool:
        """Jump to frame and optionally fit to window."""
        ea = self._ea_for(idx)
        if ea == BADADDR:
            return False
        
        ida_kernwin.jumpto(ea)
        
        if self.auto_fit:
            widget = ida_kernwin.get_current_widget()
            if widget:
                try:
                    ida_graph.viewer_fit_window(widget)
                except:
                    pass
        
        ida_kernwin.process_ui_action("ProcessPendingEvents", 0)
        
        return True
    
    def _detect_frame_count(self):
        """Auto-detect total number of frames by counting sequentially."""
        if self.end is not None:
            return
        
        print("[ExportVideo] Auto-detecting frame count...")
        
        i = self.start
        while i < 1000000:
            name = self.name_fmt.format(i)
            ea = ida_name.get_name_ea(BADADDR, name)
            if ea == BADADDR:
                self.end = i - 1
                print(f"[ExportVideo] Detected {self.end - self.start + 1} frames ({self.start}-{self.end})")
                return
            i += 1
        
        print("[ExportVideo] WARNING: Reached limit (1M frames), using that as end")
        self.end = 999999
    
    def _wait_for_file(self, filepath, timeout=5.0, check_interval=0.01):
        """Wait for file to exist on disk.
        
        Args:
            filepath: Path to file to check
            timeout: Maximum seconds to wait
            check_interval: Seconds between checks
            
        Returns:
            True if file exists, False if timeout
        """
        start_time = time.time()
        while time.time() - start_time < timeout:
            if os.path.exists(filepath) and os.path.getsize(filepath) > 0:
                return True
            time.sleep(check_interval)
        return False
    
    def _capture_ida_window(self, filepath):
        """Capture IDA window screenshot using platform-specific methods."""
        try:
            import ctypes
            from ctypes import wintypes
            
            ida_kernwin.hide_wait_box()
            time.sleep(0.02)
            
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            
            if hwnd:
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                screenshot = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom))
                screenshot.save(filepath, 'PNG')
                return True
            else:
                screenshot = ImageGrab.grab()
                screenshot.save(filepath, 'PNG')
                return True
                
        except Exception as e:
            print(f"[ExportVideo] ERROR: {e}")
            return False
    
    def export_frames(self):
        """Export all frames as PNG images."""
        self._detect_frame_count()
        
        if self.end is None:
            print("[ExportVideo] ERROR: Could not detect frames")
            return False
        
        os.makedirs(self.output_dir, exist_ok=True)
        
        skip_count = 0
        if self.skip_existing:
            for i in range(self.start, self.end + 1):
                filepath = os.path.join(self.output_dir, f"frame_{i:06d}.png")
                if os.path.exists(filepath) and os.path.getsize(filepath) > 0:
                    skip_count += 1
            if skip_count > 0:
                print(f"[ExportVideo] Found {skip_count} existing frames (will skip)")
        
        total_frames = self.end - self.start + 1
        frames_to_capture = total_frames - skip_count
        
        print(f"[ExportVideo] Exporting {total_frames} frames ({frames_to_capture} to capture, {skip_count} to skip)")
        print(f"[ExportVideo] Output directory: '{self.output_dir}'")
        print("[ExportVideo] IMPORTANT: Keep IDA window focused and visible!")
        print("[ExportVideo] Starting in 2 seconds...")
        time.sleep(2)
        
        ida_kernwin.hide_wait_box()
        time.sleep(1)
        
        captured = 0
        skipped = 0
        
        for i in range(self.start, self.end + 1):
            filepath = os.path.join(self.output_dir, f"frame_{i:06d}.png")
            
            if self.skip_existing and os.path.exists(filepath) and os.path.getsize(filepath) > 0:
                skipped += 1
                if i % 100 == 0:
                    print(f"[ExportVideo] Progress: {i}/{self.end}")
                continue
            
            if i % 10 == 0:
                progress_pct = (i - self.start) / total_frames * 100
                print(f"[ExportVideo] Progress: {i}/{self.end} ({progress_pct:.1f}%, {captured} captured, {skipped} skipped)")
            
            if not self._jump_to(i):
                print(f"[ExportVideo] ERROR: Could not jump to frame {i}")
                return False
            
            ida_kernwin.process_ui_action("ProcessPendingEvents", 0)
            ida_kernwin.hide_wait_box()
            
            if not self._capture_ida_window(filepath):
                print(f"[ExportVideo] ERROR: Failed to capture frame {i}")
                return False
            
            if not self._wait_for_file(filepath, timeout=5.0):
                print(f"[ExportVideo] ERROR: Frame {i} not found on disk after capture")
                return False
            
            captured += 1
        
        print(f"[ExportVideo] Successfully exported {captured} frames (skipped {skipped})!")
        return True
    
    def compile_video(self, ffmpeg_path="ffmpeg"):
        """Compile screenshots into video using ffmpeg."""
        print(f"[ExportVideo] Compiling video at {self.fps} FPS...")
        
        input_pattern = os.path.join(self.output_dir, "frame_%06d.png")
        output_path = os.path.join(self.output_dir, self.video_filename)
        
        cmd = [
            ffmpeg_path,
            "-framerate", str(self.fps),
            "-i", input_pattern,
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-crf", "18",
            "-y",
            output_path
        ]
        
        try:
            print(f"[ExportVideo] Running: {' '.join(cmd)}")
            result = subprocess.run(cmd, capture_output=True, text=True)
            
            if result.returncode == 0:
                print(f"[ExportVideo] Video saved to: {output_path}")
                return True
            else:
                print(f"[ExportVideo] ERROR: ffmpeg failed:\n{result.stderr}")
                return False
                
        except FileNotFoundError:
            print(f"[ExportVideo] ERROR: ffmpeg not found. Install it or specify path.")
            return False
        except Exception as e:
            print(f"[ExportVideo] ERROR: {e}")
            return False
    
    def export_and_compile(self, ffmpeg_path="ffmpeg"):
        """Export frames and compile video in one go."""
        if self.export_frames():
            return self.compile_video(ffmpeg_path)
        return False


if __name__ == "__main__":
    exporter = VideoExporter(
        name_fmt="frame_{:06d}",
        output_dir="video_export",
        fps=30,
        start=0,
        end=None,  # auto find
        auto_fit=True,
        video_filename="bad_apple.mp4",
        skip_existing=True  # skip if exists?
    )
    
    print("[ExportVideo] Video Exporter Ready!")
    print("[ExportVideo] Commands:")
    print("[ExportVideo]   exporter.export_frames()              - Export all frames as PNG")
    print("[ExportVideo]   exporter.compile_video()              - Compile PNGs to video (requires ffmpeg)")
    print("[ExportVideo]   exporter.export_and_compile()         - Do both steps")
    print()
    print("[ExportVideo] Example:")
    print("[ExportVideo]   exporter.export_and_compile()         - Run full export+compile")
    print("[ExportVideo]   exporter.skip_existing = False        - Re-export all frames (overwrite)")
    print("[ExportVideo]   exporter.end = 100                     - Limit to first 100 frames")
    print("[ExportVideo]   exporter.auto_fit = False              - Disable auto-fit for speed")
