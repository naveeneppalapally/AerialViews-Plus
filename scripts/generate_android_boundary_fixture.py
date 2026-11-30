"""Generate synthetic audiovisual test input; never catalog or publish it."""
from pathlib import Path
import subprocess


def main():
    output = Path(__file__).resolve().parents[1] / 'app/src/androidTest/assets/curation-boundary-fixture.mp4'
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i',
                    'testsrc2=size=96x64:rate=4:duration=184', '-f', 'lavfi', '-i',
                    'sine=frequency=440:sample_rate=32000:duration=184', '-c:v', 'libx264',
                    '-preset', 'ultrafast', '-crf', '35', '-g', '32', '-c:a', 'aac', '-b:a', '24k',
                    '-movflags', '+faststart', str(output)], check=True)
    print(output)


if __name__ == '__main__':
    main()
