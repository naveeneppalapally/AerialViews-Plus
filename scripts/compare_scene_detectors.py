"""Local diagnostic only: synthetic cuts, gradual dissolve and natural motion.

Run in the isolated detector environment. No footage quality/production claims.
Every detected frame is mapped to ffprobe PTS, not frame_count / rounded FPS.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from curation.v2.media import inspect_ffmpeg


def make_fixture(path):
    height, width, fps = 144, 256, 24
    y, x = np.mgrid[:height, :width]
    process = subprocess.Popen(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
          '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{width}x{height}', '-framerate', str(fps),
          '-i', '-', '-c:v', 'libx264', '-crf', '18', '-pix_fmt', 'yuv420p', str(path)], stdin=subprocess.PIPE)
    try:
        for frame in range(20 * fps):
            t = frame / fps
            a = np.stack([(np.sin((x + t * 2) / 15) + 1) * 110, (np.sin(y / 20) + 1) * 110,
                          np.full_like(x, 50)], axis=-1)
            b = np.stack([np.full_like(x, 170), (np.cos((x - t * 2) / 12) + 1) * 80,
                          (np.cos(y / 8) + 1) * 100], axis=-1)
            alpha = 0 if t < 6 else (1 if t < 12 else max(0, 1 - (t - 12) / 2))
            pixels = ((1 - alpha) * a + alpha * b).astype('uint8')
            process.stdin.write(pixels.tobytes())
    finally:
        process.stdin.close()
        if process.wait() != 0:
            raise RuntimeError('Fixture encoding failed')


def compare(path):
    start = time.monotonic()
    ff = inspect_ffmpeg(path, {'local_analysis': True, 'evidence': 'generated synthetic fixture'})
    ff_time = time.monotonic() - start
    from scenedetect import open_video, SceneManager
    from scenedetect.detectors import AdaptiveDetector
    import cv2, scenedetect
    pts = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_frames',
                      '-show_entries', 'frame=best_effort_timestamp_time', '-of', 'json', str(path)]))['frames']
    start = time.monotonic()
    video = open_video(str(path))
    manager = SceneManager()
    # Short detection separation, NEVER the 180-second acceptance length.
    manager.add_detector(AdaptiveDetector(adaptive_threshold=3.0, min_scene_len=1, window_width=2, min_content_val=15.0))
    manager.detect_scenes(video, show_progress=False)
    cuts = manager.get_cut_list()
    # Map detector frame indices to decoded presentation timestamps.
    cut_pts = [round(float(pts[c.get_frames()]['best_effort_timestamp_time']) * 1000) for c in cuts]
    return {'measurement_kind': 'SYNTHETIC_LOCAL_CPU', 'ground_truth': {'cut_ms': [6000], 'dissolve_envelope_ms': [12000, 14000]},
            'ffmpeg': {'seconds': ff_time, 'cut_leads_ms': ff['cut_leads_ms'], 'frames': ff['frames']},
            'adaptive': {'seconds': time.monotonic() - start, 'cut_leads_ms': cut_pts,
                         'scenedetect': scenedetect.__version__, 'opencv': cv2.__version__, 'min_scene_len_frames': 1},
            'conclusion_scope': 'Diagnostic only. Neither point detector certifies complete dissolve/title/audio envelopes.'}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', required=True)
    args = p.parse_args()
    directory = Path(args.output)
    directory.mkdir(parents=True, exist_ok=True)
    media = directory / 'synthetic.mp4'
    make_fixture(media)
    result = compare(media)
    (directory / 'detector-comparison.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result))
