"""Read-only MongoDB showcase selection; stdout contains statistics, never samples.

Run on the data host with its existing scat-hermes Python environment.
No application startup, index creation, database writes, or raw-data files.
"""
import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from dotenv import dotenv_values
from pymongo import MongoClient


def emit(value):
    print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--scan', action='store_true')
    parser.add_argument('--batch', default='scat20161015_20161021')
    parser.add_argument('--limit', type=int, default=1200)
    args = parser.parse_args()
    env = dotenv_values(Path('/home/h3c/project/python/scat-hermes-platform/.env'))
    client = MongoClient(env['FLIGHT_MONGO_URI'], appname='readme-readonly-statistics',
                         serverSelectionTimeoutMS=8000, socketTimeoutMS=120000)
    collection = client[env.get('FLIGHT_MONGO_DB', 'flight_data')][env.get('SCAT_FLIGHTS_COLLECTION', 'scat_flights')]
    if not args.scan:
        pipeline = [{'$group': {'_id': '$source.batch', 'flights': {'$sum': 1},
                     'points': {'$sum': {'$size': {'$ifNull': ['$plots', []]}}}}},
                    {'$sort': {'flights': -1}}]
        emit({'inventory': list(collection.aggregate(pipeline, maxTimeMS=60000))})
        return
    projection = {'_id': 0, 'source': 1, 'plots.time_of_track': 1,
                  'plots.I062/105': 1, 'plots.I062/136': 1,
                  'plots.I062/185': 1, 'plots.I062/220': 1}
    candidates = []
    scanned = 0
    for doc in collection.find({'source.batch': args.batch}, projection).sort('source.external_id', 1).limit(args.limit).batch_size(12):
        scanned += 1
        plots = doc.get('plots', [])
        # Match the tool's maximum 100-point page, also testing distributed pages.
        for stride in (1, 2, 5, 10, 20):
            width = 100 * stride
            starts = sorted(set([0, max(0, (len(plots)-width)//2), max(0, len(plots)-width)]))
            for start in starts:
                window = plots[start:start+width:stride]
                if len(window) < 80:
                    continue
                rows = []
                for p in window:
                    pos, alt, vel, roc = [p.get(k) or {} for k in ('I062/105', 'I062/136', 'I062/185', 'I062/220')]
                    try:
                        t = p['time_of_track']
                        t = t if isinstance(t, datetime) else datetime.fromisoformat(t.replace('Z', '+00:00'))
                        t = (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()
                        rows.append([t, float(pos['lat']), float(pos['lon']),
                                     float(alt['measured_flight_level'])*30.48,
                                     float(vel['vx']), float(vel['vy']), float(roc['rocd'])*0.00508])
                    except (KeyError, TypeError, ValueError):
                        continue
                if len(rows) != len(window):
                    continue
                a = np.array(rows)
                if not np.isfinite(a).all() or np.any(np.diff(a[:, 0]) <= 0):
                    continue
                dt = np.diff(a[:, 0]); median_dt = float(np.median(dt))
                if dt.max() > max(30, median_dt*3):
                    continue
                lat, lon = a[:, 1], a[:, 2]
                if np.any(np.abs(lat)>90) or np.any(np.abs(lon)>180):
                    continue
                x = (lon-lon.mean())*111.195*math.cos(math.radians(float(lat.mean())))
                y = (lat-lat.mean())*111.195
                spans = np.array([np.ptp(x), np.ptp(y)])
                if spans.min() < 3:
                    continue
                xy = np.column_stack([x, y]); steps = np.linalg.norm(np.diff(xy, axis=0), axis=1)
                if np.max(steps*1000/dt) > 380:
                    continue
                bins = np.minimum(((xy-xy.min(axis=0))/spans*4).astype(int), 3)
                counts = np.bincount(bins[:, 0]*4+bins[:, 1], minlength=16)
                aspect = float(spans.min()/spans.max())
                concentration = float(counts.max()/len(a))
                core = (np.percentile(xy, 95, axis=0)-np.percentile(xy, 5, axis=0))/spans
                if aspect < .32 or concentration > .30 or core.min() < .65:
                    continue
                heading = np.unwrap(np.arctan2(a[:, 4], a[:, 5]))
                turn = float(np.ptp(heading)*180/np.pi)
                speed = np.hypot(a[:, 4], a[:, 5])
                hspan = float(np.ptp(a[:, 3]))
                if hspan < 1 or np.ptp(speed) < 1:
                    continue
                height_bins = np.histogram(a[:, 3], bins=5)[0]
                speed_bins = np.histogram(speed, bins=5)[0]
                height_peak = float(height_bins.max()/len(a))
                base = aspect*(1-concentration)*float(core.min())
                r = {'batch': args.batch, 'external_id': doc['source']['external_id'],
                     'total_points': len(plots), 'start': start, 'limit': 100,
                     'every_nth': stride, 'returned': len(a),
                     'duration_s': round(float(np.ptp(a[:, 0])), 1),
                     'time_range_utc': [datetime.fromtimestamp(float(t), timezone.utc).isoformat() for t in (a[0, 0], a[-1, 0])],
                     'span_km': np.round(spans, 2).tolist(), 'aspect': round(aspect, 3),
                     'max_cell_fraction_4x4': round(concentration, 3),
                     'core_span_ratio_min': round(float(core.min()), 3),
                     'altitude_range_m': np.round([a[:, 3].min(), a[:, 3].max()], 1).tolist(),
                     'altitude_equal_width_5bin_counts': height_bins.tolist(),
                     'speed_equal_width_5bin_counts': speed_bins.tolist(),
                     'vertical_speed_positive_zero_negative_counts': [int(np.sum(a[:, 6] > .5)), int(np.sum(np.abs(a[:, 6]) <= .5)), int(np.sum(a[:, 6] < -.5))],
                     'speed_p05_p50_p95_mps': np.round(np.percentile(speed, [5, 50, 95]), 2).tolist(),
                     'vertical_speed_p05_p50_p95_mps': np.round(np.percentile(a[:, 6], [5, 50, 95]), 2).tolist(),
                     'heading_span_deg': round(turn, 1),
                     'median_gap_s': round(median_dt, 2), 'max_gap_s': round(float(dt.max()), 2),
                     'score_height': round(base*min(hspan/2000, 1), 4),
                     'score_turn': round(base*min(turn/120, 1), 4),
                     'score_profile': round(base*min(hspan/3000, 1)*min(float(np.ptp(speed))/60, 1)*(1-height_peak), 4)}
                candidates.append(r)
        if scanned % 200 == 0:
            emit({'progress_flights': scanned, 'qualified_windows': len(candidates)})
    results = {}
    for kind in ('height', 'turn', 'profile'):
        seen, best = set(), []
        for r in sorted(candidates, key=lambda r: r['score_'+kind], reverse=True):
            if r['external_id'] not in seen:
                seen.add(r['external_id']); best.append(r)
            if len(best) == 5:
                break
        results[kind] = best
    emit({'scanned_flights': scanned, 'qualified_windows': len(candidates), 'results': results})
    client.close()


if __name__ == '__main__':
    main()
