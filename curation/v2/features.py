"""Optional measured diagnostics. None of these is a pristine-quality veto.

OpenCV is an experimental CPU tool, not a core/worker import dependency.
No DGC or text-OpenCLIP threshold establishes watermark absence or quality.
"""
import json
import math
import subprocess
import numpy as np


def global_motion(previous, current, elapsed_seconds):
    if not math.isfinite(elapsed_seconds) or elapsed_seconds <= 0:
        raise ValueError('Actual increasing presentation timestamps required')
    import cv2
    prev = cv2.cvtColor(previous, cv2.COLOR_RGB2GRAY)
    curr = cv2.cvtColor(current, cv2.COLOR_RGB2GRAY)
    points = cv2.goodFeaturesToTrack(prev, maxCorners=200, qualityLevel=.01, minDistance=8)
    if points is None or len(points) < 12:
        return {'state': 'UNCERTAIN', 'reason': 'insufficient global texture'}
    moved, valid, _ = cv2.calcOpticalFlowPyrLK(prev, curr, points, None)
    good = valid.reshape(-1).astype(bool)
    if good.sum() < 12:
        return {'state': 'UNCERTAIN', 'reason': 'insufficient tracks'}
    affine, inliers = cv2.estimateAffinePartial2D(points[good], moved[good], method=cv2.RANSAC)
    if affine is None or inliers.mean() < .6:
        return {'state': 'UNCERTAIN', 'reason': 'motion cannot be attributed to global camera'}
    return {'state': 'MEASURED', 'inlier_fraction': float(inliers.mean()),
            'translation_px_per_second': [float(affine[0, 2] / elapsed_seconds), float(affine[1, 2] / elapsed_seconds)],
            'roll_degrees': math.degrees(math.atan2(affine[1, 0], affine[0, 0])),
            'scale': math.hypot(affine[0, 0], affine[1, 0]), 'quality_verdict': 'NONE'}


def corner_persistence(frames):
    if len(frames) < 3:
        return {'state': 'UNCERTAIN'}
    height, width = frames[0].shape[:2]
    h, w = max(1, height // 5), max(1, width // 5)
    regions = {'top_left': (slice(0, h), slice(0, w)), 'top_right': (slice(0, h), slice(-w, None)),
               'bottom_left': (slice(-h, None), slice(0, w)), 'bottom_right': (slice(-h, None), slice(-w, None))}
    return {'state': 'MEASURED', 'regions': {name: float(np.abs(np.diff(np.stack([f[y, x].astype('float32') for f in frames]), axis=0)).mean())
              for name, (y, x) in regions.items()}, 'quality_verdict': 'NONE',
            'limitation': 'Static scenery is persistent too. Native corner OCR/nontext review still required.'}


def difference_hash(frame):
    from PIL import Image
    grey = np.asarray(Image.fromarray(frame).convert('L').resize((9, 8)))
    bits = (grey[:, 1:] > grey[:, :-1]).flatten()
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return value


def audio_diagnostics(path, permission, timeout=120):
    if permission.get('local_analysis') is not True or not permission.get('evidence'):
        raise PermissionError('Continuous audio analysis permission required')
    probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'a',
                        '-show_entries', 'stream=index', '-of', 'json', str(path)], timeout=timeout))
    if not probe['streams']:
        return {'state': 'NO_AUDIO_STREAM_VERIFIED', 'quality_verdict': 'NONE', 'transcript': 'NOT_USED'}
    import tempfile
    # A summary is returned, not a claim that missing transcripts establish silence.
    with tempfile.TemporaryFile(mode='w+') as out:
        subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info', '-i', str(path), '-vn',
                        '-af', 'ebur128=framelog=verbose', '-f', 'null', '-'], stderr=out,
                       stdout=subprocess.DEVNULL, check=True, timeout=timeout)
        out.seek(0)
        out.seek(0, 2)
        out.seek(max(0, out.tell() - 4096))
        tail = out.read(4096)
    return {'state': 'MEASURED_LOUDNESS', 'summary': tail[tail.rfind('Summary:'):],
            'quality_verdict': 'NONE', 'limitation': 'Loudness cannot exclude speech, singing or distracting music.'}
