"""Check real, newly signed rehearsal evidence in a network-disabled CI step."""
import json
from pathlib import Path
import socket
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import termux_bundle_proof as proof


def rejects(label, check) -> None:
    try:
        check()
    except ValueError:
        print(f"Rejected {label}.")
    else:
        raise ValueError(f"Accepted {label}")


def main(folder: Path, source: str) -> None:
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise ValueError("Attestation rehearsal must be offline")
    raw = proof.read_regular(folder / "latest.json", proof.MAX_INDEX_BYTES)
    sig = proof.read_regular(folder / "latest.sigstore.json", proof.MAX_PROOF_BYTES)
    index = proof.verify_index(raw, sig, proof.REHEARSAL)
    if index["source_commit"] != source:
        raise ValueError("Rehearsal proof did not bind the exact candidate")
    print("Accepted the authentic rehearsal index using only its detached proof and pinned public root.")
    rejects("the rehearsal index as production", lambda: proof.verify_index(raw, sig, proof.PRODUCTION))
    rejects("the rehearsal certificate as production",
            lambda: proof.check_attestation(raw, sig, index, proof.PRODUCTION))
    rejects("a missing proof", lambda: proof.verify_index(raw, b"", proof.REHEARSAL))
    tampered_index = proof.encode(index | {"run_number": index["run_number"] + 1})
    rejects("a modified signed index", lambda: proof.verify_index(tampered_index, sig, proof.REHEARSAL))
    previous = subprocess.check_output(["git", "rev-parse", "HEAD^"]).decode().strip()
    rejects("the valid proof against an earlier source commit", lambda: proof.check_attestation(
        raw, sig, index | {"source_commit": previous}, proof.REHEARSAL,
    ))
    rejects("the valid proof against a different run attempt", lambda: proof.check_attestation(
        raw, sig, index | {"run_attempt": index["run_attempt"] + 1}, proof.REHEARSAL,
    ))
    bad = json.loads(sig)
    bad["dsseEnvelope"]["signatures"][0]["sig"] = "AAAA"
    rejects("a changed signature", lambda: proof.verify_index(raw, proof.encode(bad), proof.REHEARSAL))


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
