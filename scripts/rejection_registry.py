#!/usr/bin/env python3
"""
rejection_registry.py: Advanced Rejection Calculator & Blacklist Manager for AerialViews+.
1. Tracks, merges, and calculates metrics on all rejected YouTube candidates across all pipeline stages.
2. Calculates query collision rates (how frequently incoming search candidates hit previously rejected URLs).
3. Provides adaptive query mutation to steer search crawlers away from depleted SEO ranking pages.
"""

import os
import sys
import json
import re
from datetime import datetime, timezone
from collections import Counter
from pathlib import Path

DEFAULT_REGISTRY_PATH = "curation_state/rejected_videos.json"
MASTER_APPROVED_PATH = "app/src/main/assets/curated_youtube_seed.json"

class RejectionRegistry:
    def __init__(self, registry_path=DEFAULT_REGISTRY_PATH, approved_path=MASTER_APPROVED_PATH):
        self.registry_path = Path(registry_path)
        self.approved_path = Path(approved_path)
        self.rejected_map = {}
        self.approved_ids = set()
        self.load()

    def load(self):
        """Loads both the rejection database and the approved catalog."""
        if self.registry_path.exists():
            try:
                with open(self.registry_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for item in data:
                        vid = item.get("videoId")
                        if vid:
                            self.rejected_map[vid] = item
            except Exception as e:
                print(f"⚠️ Error loading rejection registry: {e}")

        if self.approved_path.exists():
            try:
                with open(self.approved_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for item in data:
                        vid = item.get("videoId")
                        if vid:
                            self.approved_ids.add(vid)
            except Exception as e:
                print(f"⚠️ Error loading approved catalog: {e}")

    def save(self):
        """Persists the updated rejection map to disk."""
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.registry_path, "w", encoding="utf-8") as f:
            json.dump(list(self.rejected_map.values()), f, indent=2)

    def record_rejection(self, video_id, title, stage, reason, decision="VETOED", watermark="none"):
        """Records a new rejected video with timestamp and explicit reason."""
        now_iso = datetime.now(timezone.utc).isoformat()
        self.rejected_map[video_id] = {
            "videoId": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "title": title,
            "stage": stage,
            "decision": decision,
            "watermark": watermark,
            "reason": reason,
            "rejectedAt": now_iso
        }

    def is_blacklisted(self, video_id):
        """Checks if a video ID is either already rejected or already approved."""
        return (video_id in self.rejected_map) or (video_id in self.approved_ids)

    def calculate_collision_rate(self, candidate_ids: list[str]) -> dict:
        """Calculates what percentage of candidate IDs hit the rejected list or approved catalog."""
        if not candidate_ids:
            return {"total": 0, "rejected_hits": 0, "approved_hits": 0, "collision_rate": 0.0, "is_exhausted": False}

        rejected_hits = [vid for vid in candidate_ids if vid in self.rejected_map]
        approved_hits = [vid for vid in candidate_ids if vid in self.approved_ids]
        total_blocked = len(rejected_hits) + len(approved_hits)
        rate = (total_blocked / len(candidate_ids)) * 100.0

        return {
            "total_candidates": len(candidate_ids),
            "rejected_hits": len(rejected_hits),
            "approved_hits": len(approved_hits),
            "clean_new_candidates": len(candidate_ids) - total_blocked,
            "collision_rate_percent": round(rate, 2),
            "is_exhausted": rate >= 40.0
        }

    def calculate_metrics(self) -> dict:
        """Calculates deep analytics on rejection stages and common failure causes."""
        total_rejected = len(self.rejected_map)
        stage_counts = Counter(item.get("stage", "UNKNOWN") for item in self.rejected_map.values())
        watermark_counts = Counter(item.get("watermark", "none") for item in self.rejected_map.values() if item.get("watermark") != "none")

        reasons = [item.get("reason", "") for item in self.rejected_map.values()]
        rapid_cuts = sum(1 for r in reasons if "cut" in r.lower() or "pacing" in r.lower() or "montage" in r.lower())
        letterbox = sum(1 for r in reasons if "letterbox" in r.lower() or "pillarbox" in r.lower() or "bars" in r.lower())
        speech = sum(1 for r in reasons if "spoken" in r.lower() or "vlog" in r.lower() or "talking" in r.lower())
        watermark = sum(1 for r in reasons if "watermark" in r.lower() or "logo" in r.lower())
        humans = sum(1 for r in reasons if "human" in r.lower() or "people" in r.lower() or "reflection" in r.lower())

        return {
            "total_rejected_videos": total_rejected,
            "total_approved_videos": len(self.approved_ids),
            "stage_breakdown": dict(stage_counts),
            "failure_reasons_breakdown": {
                "rapid_jump_cuts_or_montage": rapid_cuts,
                "watermark_or_logo_detected": watermark,
                "letterbox_or_pillarbox_black_bars": letterbox,
                "vlogger_speech_detected": speech,
                "human_presence_detected": humans
            },
            "top_watermark_types": dict(watermark_counts.most_common(5))
        }

    def print_summary_report(self):
        """Prints a human-readable diagnostic report of the rejected list."""
        metrics = self.calculate_metrics()
        print("="*75)
        print("📊 AerialViews+ Rejection Registry & Blacklist Analytics")
        print("="*75)
        print(f"Total Blocklisted Videos  : {metrics['total_rejected_videos'] + metrics['total_approved_videos']}")
        print(f"  ↳ Total Rejected Videos : {metrics['total_rejected_videos']}")
        print(f"  ↳ Total Approved Videos : {metrics['total_approved_videos']}")
        print("\n📌 Rejections by Funnel Stage:")
        for stage, count in metrics["stage_breakdown"].items():
            pct = (count / metrics["total_rejected_videos"] * 100) if metrics["total_rejected_videos"] else 0
            print(f"  • {stage:26} : {count:3d} ({pct:5.1f}%)")

        print("\n🔍 Root Cause Breakdown:")
        for reason, count in metrics["failure_reasons_breakdown"].items():
            print(f"  • {reason.replace('_', ' ').title():32} : {count:3d}")

        if metrics["top_watermark_types"]:
            print("\n🚫 Top Watermark / Overlay Signatures:")
            for wm, count in metrics["top_watermark_types"].items():
                print(f"  • {wm:32} : {count:3d}")
        print("="*75)

    def generate_mutated_queries(self, base_category: str) -> list[str]:
        """
        Adaptive Query Mutator: If a search category suffers from high rejection collisions,
        generates diversified, non-overlapping queries with deep geographical, camera, and drone tokens.
        """
        MUTATION_MAP = {
            "Nordic & Alpine Landscapes": [
                "Geirangerfjord Norway drone 4K scenery relaxed -vlog",
                "Lofoten islands aerial ultra HD landscape Cineflex -vlog",
                "Senja Norway drone 4K midnight sun tranquil continuous",
                "Hardangerfjord Norway 4K drone flight calm waters",
                "Sognefjord aerial drone 4K cinematic mountain glide -vlog"
            ],
            "Swiss Alps & Mountain Panoramas": [
                "Zermatt Matterhorn aerial drone 4K landscape continuous -vlog",
                "Lauterbrunnen valley Switzerland 4K drone glide serene",
                "Dolomites Italy aerial drone 4K mountain peaks sunrise",
                "Bernese Oberland Switzerland 4K drone flyover Cineflex",
                "Grindelwald Switzerland 4K drone flight winter snow -vlog"
            ],
            "Helicopter City Panoramas (Cineflex)": [
                "Manhattan New York 4K aerial Cineflex twilight continuous",
                "Chicago skyline 4K aerial helicopter Cineflex flight -vlog",
                "Tokyo Japan 4K aerial helicopter night skyline continuous",
                "Sydney Harbour 4K aerial Cineflex sunrise continuous -vlog",
                "London Thames 4K aerial helicopter slow glide continuous"
            ],
            "Space & Earth Orbit (NASA ISS)": [
                "NASA ISS Earth orbit 4K Aurora Australis ultra HD",
                "International Space Station 4K Earth flyover ocean storm",
                "NASA 4K Earth orbit night city lights time lapse continuous",
                "Earth from space ISS 4K Pacific ocean daytime orbit",
                "ISS 4K flyover Europe Mediterranean night orbit continuous"
            ],
            "Marine & Coral Reefs (BBC Earth)": [
                "Raja Ampat coral reef 4K slow drift underwater ambient -vlog",
                "Great Barrier Reef 4K underwater drone slow drift BBC",
                "Red Sea coral garden 4K ultra HD slow ambient drift",
                "Maldives turquoise reef underwater 4K ambient relaxation",
                "Cenote Mexico crystal clear underwater 4K slow glide -vlog"
            ]
        }
        return MUTATION_MAP.get(base_category, [base_category])


if __name__ == "__main__":
    registry = RejectionRegistry()
    registry.print_summary_report()
