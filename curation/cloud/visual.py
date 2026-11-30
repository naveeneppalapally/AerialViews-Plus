"""CPU framing measurements and overlay inspection leads, never quality approvals.

Decode one high-resolution sampled frame at a time into memory. Original source
PTS are retained by select, not reconstructed from frame numbers. OCR silence
does not prove watermark absence; nontext marks require visual adjudication.
No MP4, signed URL, API key or decoded frame enters durable metadata.
"""
import hashlib
import io
import json
import math
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from dataclasses import asdict
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from curation.v2.contracts import Interval

VERSION = 'native-frame-framing-ocr-leads-v2'
OCR_THREADS = 1
DEFAULTS = {'interval_ms': 1000, 'max_frames': 1800, 'max_width': 3840,
            'max_height': 2160, 'timeout_seconds': 600, 'ocr_timeout_seconds': 8,
            'aspect_tolerance': 0.01, 'black_threshold': 12, 'edge_tolerance': 0.005,
            'max_evidence_bytes': 16*1024*1024}
REGIONS = ('FULL_FRAME', 'TOP_LEFT', 'TOP_RIGHT', 'BOTTOM_LEFT', 'BOTTOM_RIGHT')
OCR_DATA_SHA256 = '7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2'
OCR_DATA_URL = 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/87416418657359cb625c412a48b6e1d6d41c29bd/eng.traineddata'


@lru_cache(maxsize=8)
def file_identity(path, size, modified_ns):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def ocr_runtime():
    executable = shutil.which('tesseract')
    directory = os.environ.get('TESSDATA_PREFIX')
    data = Path(directory)/'eng.traineddata' if directory else None
    if executable is None or data is None or not data.is_file():
        return None
    if data.stat().st_size > 8*1024*1024:
        return None
    def identity(path):
        stat = path.stat()
        return file_identity(str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    data_hash = identity(data)
    if data_hash != OCR_DATA_SHA256:
        return None
    return {'engine': 'TESSERACT', 'binary_sha256': identity(Path(executable)),
            'language': 'eng', 'data_sha256': data_hash, 'thread_limit': OCR_THREADS}


def capture(command, timeout, cancel=None, data=None, maximum=1024*1024, environment=None):
    """Bound subprocess output and interrupt blocked probe/OCR I/O without logging it."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment)
    output, overflow = bytearray(), threading.Event()
    def read():
        while chunk := process.stdout.read(65536):
            if len(output) + len(chunk) > maximum:
                overflow.set(); process.kill(); break
            output.extend(chunk)
    def write():
        try:
            process.stdin.write(data)
            process.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    reader = threading.Thread(target=read, daemon=True); reader.start()
    writer = threading.Thread(target=write, daemon=True) if data is not None else None
    if writer:
        writer.start()
    deadline = time.monotonic() + timeout
    try:
        while process.poll() is None:
            if cancel is not None and cancel.is_set():
                raise InterruptedError('Visual inspection cancelled')
            if time.monotonic() >= deadline:
                raise TimeoutError('Visual subprocess deadline')
            time.sleep(.05)
        reader.join(timeout=1)
        if overflow.is_set():
            raise ValueError('Visual subprocess output budget exceeded')
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Visual inspection cancelled')
        return process.returncode, bytes(output)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(); reader.join(timeout=1)
        if writer:
            writer.join(timeout=1)
        process.stdout.close()
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()


def settings(value=None):
    result = {**DEFAULTS, **(value or {})}
    if set(result) != set(DEFAULTS):
        raise ValueError('Unknown visual inspection setting')
    for name, low, high in (('interval_ms', 250, 2000), ('max_frames', 1, 3600),
                           ('max_width', 320, 3840), ('max_height', 180, 2160),
                           ('timeout_seconds', 1, 1800), ('ocr_timeout_seconds', 1, 15),
                           ('black_threshold', 0, 24), ('max_evidence_bytes', 1024, 16*1024*1024)):
        if type(result[name]) is not int or not low <= result[name] <= high:
            raise ValueError('Invalid bounded visual setting: ' + name)
    for name, maximum in (('aspect_tolerance', .02), ('edge_tolerance', .01)):
        if type(result[name]) not in (int, float) or not math.isfinite(result[name]) or not 0 <= result[name] <= maximum:
            raise ValueError('Invalid TV geometry tolerance')
    return result


def geometry(stream, config):
    width, height = stream.get('width'), stream.get('height')
    if type(width) is not int or type(height) is not int or not 0 < width <= 16384 or not 0 < height <= 16384:
        raise ValueError('Measured stream dimensions required')
    sar = stream.get('sample_aspect_ratio', '1:1')
    try:
        sar = float(Fraction(sar.replace(':', '/')))
    except (ValueError, ZeroDivisionError, AttributeError):
        raise ValueError('Unknown pixel aspect ratio') from None
    if not math.isfinite(sar) or not .1 <= sar <= 10:
        raise ValueError('Invalid pixel aspect ratio')
    rotations = [d['rotation'] for d in stream.get('side_data_list', []) if 'rotation' in d]
    rotation = rotations[0] if rotations else float(stream.get('tags', {}).get('rotate', 0))
    if type(rotation) not in (int, float) or not math.isfinite(rotation) or rotation % 90:
        raise ValueError('Unresolved display rotation')
    display_width, display_height = width * sar, height
    if int(rotation) % 180:
        display_width, display_height = display_height, display_width
    ratio = display_width / display_height
    scale = min(1, config['max_width'] / display_width, config['max_height'] / display_height)
    out_width = max(2, int(display_width * scale) // 2 * 2)
    out_height = max(2, int(display_height * scale) // 2 * 2)
    return {'encoded_width': width, 'encoded_height': height, 'pixel_aspect_ratio': sar,
            'rotation_degrees': rotation, 'display_aspect_ratio': ratio,
            'output_width': out_width, 'output_height': out_height,
            'tv_aspect_state': 'NATIVE_16_9' if abs(ratio / (16 / 9) - 1) <= config['aspect_tolerance'] else 'OTHER_ASPECT',
            'color_transfer': stream.get('color_transfer', 'unknown')}


def frame_measurements(frame, config):
    # Non-black bounding boxes are leads: a dark horizon is not automatically a bar.
    gray = frame.convert('L')
    active = gray.point(lambda p: 255 if p > config['black_threshold'] else 0).getbbox()
    if active is None:
        return {'active_rectangle': None, 'edge_state': 'DARK_OR_BLACK_FRAME'}
    width, height = frame.size
    x0, y0, x1, y1 = active
    removed = max(x0 / width, (width-x1) / width, y0 / height, (height-y1) / height)
    return {'active_rectangle': list(active), 'edge_state': 'BARS_OR_DARK_EDGES' if removed > config['edge_tolerance'] else 'NO_MEASURED_BLACK_BORDER'}


def ocr_leads(frame, config, cancel=None):
    executable = shutil.which('tesseract')
    runtime = ocr_runtime()
    if not executable or runtime is None:
        return {'state': 'UNAVAILABLE', 'regions_checked': [], 'leads': []}
    width, height = frame.size
    cw, ch = max(1, width // 3), max(1, height // 4)
    regions = {'FULL_FRAME': (0, 0, width, height), 'TOP_LEFT': (0, 0, cw, ch),
        'TOP_RIGHT': (width-cw, 0, width, ch), 'BOTTOM_LEFT': (0, height-ch, cw, height),
        'BOTTOM_RIGHT': (width-cw, height-ch, width, height)}
    checked, leads = [], []
    for name, rectangle in regions.items():
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Visual inspection cancelled')
        tile = frame.crop(rectangle)
        # Full-frame pass locates central introductions; corners retain native detail.
        if name == 'FULL_FRAME':
            tile.thumbnail((1280, 720))
        encoded = io.BytesIO(); tile.save(encoded, format='PNG')
        try:
            code, output = capture([executable, 'stdin', 'stdout', '-l', 'eng', '--psm', '11', '-c', 'tessedit_create_tsv=1'],
                config['ocr_timeout_seconds'], cancel, encoded.getvalue(),
                environment={**os.environ,'OMP_THREAD_LIMIT':str(OCR_THREADS)})
        except (OSError, TimeoutError):
            if cancel is not None and cancel.is_set():
                raise InterruptedError('Visual inspection cancelled') from None
            return {'state': 'INCOMPLETE', 'regions_checked': checked, 'leads': leads}
        if code:
            return {'state': 'INCOMPLETE', 'regions_checked': checked, 'leads': leads}
        lines = output.decode('utf-8', errors='replace').splitlines()
        if not lines or lines[0].split('\t') != ['level','page_num','block_num','par_num','line_num','word_num','left','top','width','height','conf','text']:
            return {'state': 'INCOMPLETE', 'regions_checked': checked, 'leads': leads}
        checked.append(name)
        for line in lines[1:]:
            parts = line.split('\t', 11)
            if len(parts) != 12:
                continue
            try:
                confidence = float(parts[10])
                x, y, w, h = [int(v) for v in parts[6:10]]
            except ValueError:
                continue
            text = parts[11].strip()
            if not math.isfinite(confidence) or confidence < 60 or len(text) < 2 or not any(c.isalnum() for c in text):
                continue
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x+w > tile.width or y+h > tile.height:
                continue
            sx, sy = (rectangle[2]-rectangle[0]) / tile.width, (rectangle[3]-rectangle[1]) / tile.height
            leads.append({'region': name, 'text': text[:160], 'ocr_confidence': confidence,
                'rectangle': [round(rectangle[0]+x*sx), round(rectangle[1]+y*sy),
                              round(rectangle[0]+(x+w)*sx), round(rectangle[1]+(y+h)*sy)]})
            if len(leads) > 1000:
                raise ValueError('OCR lead budget exceeded')
    return {'state': 'COMPLETE_SAMPLED_FRAME', 'regions_checked': checked, 'leads': leads, 'runtime': runtime}


def inspect_stream(url, bounds, config=None, cancel=None):
    config = settings(config)
    if cancel is not None and cancel.is_set():
        raise InterruptedError('Visual inspection cancelled')
    # No source URL or unfiltered ffprobe/FFmpeg diagnostic enters returned evidence.
    code, output = capture(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_streams',
                            '-of', 'json', url], min(60, config['timeout_seconds']), cancel)
    if code:
        raise OSError('Visual stream metadata unavailable')
    streams = json.loads(output).get('streams', [])
    if len(streams) != 1:
        raise ValueError('Exactly one selected visual stream required')
    measured = geometry(streams[0], config)
    width, height = measured['output_width'], measured['output_height']
    interval = config['interval_ms'] / 1000
    filters = f"trim=start={bounds.start_ms/1000:.3f}:end={bounds.end_ms/1000:.3f},select='isnan(prev_selected_t)+gte(t-prev_selected_t,{interval})',scale={width}:{height},setsar=1,showinfo"
    command = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info', '-copyts', '-seek_timestamp', '1',
        '-ss', f'{bounds.start_ms/1000:.3f}', '-noaccurate_seek', '-threads', '2', '-i', url, '-to', f'{bounds.end_ms/1000:.3f}',
        '-map', '0:v:0', '-an', '-threads', '2', '-vf', filters, '-fps_mode', 'passthrough',
        '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1']
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stopped, expired = threading.Event(), threading.Event()
    timestamps = queue.Queue(maxsize=4)
    def stop():
        expired.set()
        if process.poll() is None:
            process.kill()
    timer = threading.Timer(config['timeout_seconds'], stop); timer.start()
    def logs():
        for raw in process.stderr:
            match = re.search(rb'\bn:\s*\d+\s+pts:.*?pts_time:([\d.eE+-]+)', raw)
            if match:
                value = float(match[1])
                while not stopped.is_set():
                    try:
                        timestamps.put(value, timeout=.2); break
                    except queue.Full:
                        pass
        while not stopped.is_set():
            try:
                timestamps.put(None, timeout=.2); break
            except queue.Full:
                pass
    def monitor():
        while not stopped.wait(.2):
            if cancel is not None and cancel.is_set():
                if process.poll() is None:
                    process.kill()
                return
    reader = threading.Thread(target=logs, daemon=True); reader.start()
    watcher = threading.Thread(target=monitor, daemon=True); watcher.start()
    samples, evidence_bytes = [], 0
    try:
        from PIL import Image
        while True:
            raw = process.stdout.read(width * height * 3)
            if not raw:
                break
            if len(raw) != width * height * 3:
                raise OSError('Incomplete visual frame')
            try:
                at = timestamps.get(timeout=2)
            except queue.Empty:
                raise ValueError('Missing source PTS for visual frame') from None
            if at is None or not math.isfinite(at):
                raise ValueError('Invalid source PTS for visual frame')
            at_ms = round(at * 1000)
            if not bounds.start_ms <= at_ms < bounds.end_ms or (samples and at_ms <= samples[-1]['at_ms']):
                raise ValueError('Visual frame clock mismatch')
            if len(samples) >= config['max_frames']:
                raise TimeoutError('Visual sample budget exhausted; retain resumable work')
            frame = Image.frombytes('RGB', (width, height), raw)
            sample = {'at_ms': at_ms, 'frame_sha256': hashlib.sha256(raw).hexdigest(),
                      **frame_measurements(frame, config), 'overlay': ocr_leads(frame, config, cancel)}
            evidence_bytes += len(json.dumps(sample).encode())
            if evidence_bytes > config['max_evidence_bytes']:
                raise ValueError('Visual evidence memory budget exceeded; subdivide without discarding leads')
            samples.append(sample)
            if cancel is not None and cancel.is_set():
                raise InterruptedError('Visual inspection cancelled')
        code = process.wait()
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Visual inspection cancelled')
        if expired.is_set():
            raise TimeoutError('Visual inspection runtime exhausted')
        if code or not samples:
            raise OSError('Incomplete visual decode')
        # Sparse samples establish their measured sampling grid, not every-frame absence.
        gap = config['interval_ms'] + 100
        if (samples[0]['at_ms'] > bounds.start_ms + 100 or samples[-1]['at_ms'] < bounds.end_ms-gap
                or any(b['at_ms']-a['at_ms'] > gap for a,b in zip(samples,samples[1:]))):
            raise ValueError('Incomplete measured visual sampling coverage')
        return {'version': VERSION, 'clock': 'ABSOLUTE_SOURCE_MILLISECONDS', 'bounds': asdict(bounds),
                'config': config, 'geometry': measured, 'samples': samples,
                'coverage': 'COMPLETE_CONFIGURED_SAMPLING_GRID', 'watermark_absence_certified': False,
                'raw_video_saved': False, 'decoded_frames_saved': False}
    finally:
        stopped.set(); timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait(); reader.join(timeout=2); watcher.join(timeout=2)
        process.stdout.close(); process.stderr.close()


def validate_evidence(evidence, bounds):
    if (not isinstance(evidence, dict) or evidence.get('version') != VERSION
            or evidence.get('clock') != 'ABSOLUTE_SOURCE_MILLISECONDS'
            or evidence.get('coverage') != 'COMPLETE_CONFIGURED_SAMPLING_GRID'
            or evidence.get('watermark_absence_certified') is not False
            or evidence.get('raw_video_saved') is not False or evidence.get('decoded_frames_saved') is not False):
        raise ValueError('Missing/current independent visual evidence required')
    covered = Interval(**evidence['bounds'])
    if not covered.contains(bounds):
        raise ValueError('Visual evidence does not cover candidate')
    config = settings(evidence['config'])
    measured = evidence['geometry']
    # Recompute from the measured probe fields instead of trusting an aspect label.
    derived = geometry({'width': measured['encoded_width'], 'height': measured['encoded_height'],
        'sample_aspect_ratio': str(measured['pixel_aspect_ratio']),
        'side_data_list': [{'rotation': measured['rotation_degrees']}],
        'color_transfer': measured['color_transfer']}, config)
    if measured != derived:
        raise ValueError('Contradictory measured display geometry')
    if min(measured['output_width'], measured['output_height']) < 1080:
        raise ValueError('Native-detail overlay screening requires at least 1080 pixels on the short side')
    ratio = measured.get('display_aspect_ratio')
    if (type(ratio) not in (int, float) or not math.isfinite(ratio)
            or abs(ratio/(16/9)-1) > config['aspect_tolerance']
            or measured.get('tv_aspect_state') != 'NATIVE_16_9'):
        raise ValueError('Full-screen playlist requires measured native 16:9 framing')
    if measured.get('color_transfer') in ('smpte2084', 'arib-std-b67'):
        raise ValueError('HDR analysis conversion requires separate calibration')
    samples = evidence['samples']
    if (not samples or len(samples) > config['max_frames'] or
            sum(len(json.dumps(s).encode()) for s in samples) > config['max_evidence_bytes']):
        raise ValueError('Invalid visual evidence budget')
    previous = None
    relevant = []
    for sample in samples:
        at = sample['at_ms']
        if type(at) is not int or not covered.start_ms <= at < covered.end_ms or (previous is not None and at <= previous):
            raise ValueError('Unordered/out-of-range visual evidence')
        if previous is not None and at-previous > config['interval_ms']+100:
            raise ValueError('Visual coverage gap')
        previous = at
        if not re.fullmatch(r'[a-f0-9]{64}', sample.get('frame_sha256','')):
            raise ValueError('Measured frame identity required')
        if bounds.start_ms <= at < bounds.end_ms:
            relevant.append(sample)
            if sample['edge_state'] != 'NO_MEASURED_BLACK_BORDER':
                raise ValueError('Bars/dark-edge leads require independent refinement, not blind cropping')
            overlay = sample['overlay']
            if overlay.get('state') != 'COMPLETE_SAMPLED_FRAME' or overlay.get('regions_checked') != list(REGIONS):
                raise ValueError('Incomplete high-resolution corner/full-frame overlay screening')
            runtime = overlay.get('runtime', {})
            if (runtime.get('engine') != 'TESSERACT' or runtime.get('language') != 'eng'
                    or runtime.get('data_sha256') != OCR_DATA_SHA256
                    or not re.fullmatch(r'[a-f0-9]{64}', runtime.get('binary_sha256',''))):
                raise ValueError('Pinned OCR artifact/runtime identity required')
    tolerance = config['interval_ms'] + 100
    if samples[0]['at_ms'] > covered.start_ms+100 or samples[-1]['at_ms'] < covered.end_ms-tolerance:
        raise ValueError('Incomplete inspected-window visual sampling grid')
    if not relevant or relevant[0]['at_ms'] > bounds.start_ms+tolerance or relevant[-1]['at_ms'] < bounds.end_ms-tolerance:
        raise ValueError('Incomplete candidate visual sampling grid')
    return relevant


def audit_context(evidence, bounds):
    """Carry all timestamped OCR leads into the exact audit request; absence is unknown."""
    samples = [s for s in evidence['samples'] if bounds.start_ms <= s['at_ms'] < bounds.end_ms]
    leads = [{'at_ms': s['at_ms'], 'edge_state': s['edge_state'], 'overlay': s['overlay']}
             for s in samples if s['edge_state'] != 'NO_MEASURED_BLACK_BORDER' or s['overlay']['leads']]
    if len(json.dumps(leads).encode()) > 256*1024:
        raise ValueError('Visual audit lead budget exceeded; subdivide instead of hiding leads')
    return {'visual_inspector': evidence['version'], 'measured_geometry': evidence['geometry'],
        'sampling_interval_ms': evidence['config']['interval_ms'], 'overlay_absence_proven_by_ocr': False,
        'leads': leads,
        'instruction': 'These are inspection leads. Scene text is not automatically an overlay. Inspect graphical/faint/moving marks too; unresolved leads must prevent approval. Do not crop or erase watermarks.'}
