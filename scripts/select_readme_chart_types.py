"""Select six chart families using read-only queries and aggregate-only output.

Run via SSH stdin with the existing scat-agent Python. Raw points stay in memory.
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


def numbers(point):
    try:
        t = point['time_of_track']
        t = t if isinstance(t, datetime) else datetime.fromisoformat(t.replace('Z', '+00:00'))
        t = (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()
        p, h, v, r = [point.get(k) or {} for k in ('I062/105', 'I062/136', 'I062/185', 'I062/220')]
        return [t, float(p['lat']), float(p['lon']), float(h['measured_flight_level'])*30.48,
                float(v['vx']), float(v['vy']), float(r['rocd'])*0.00508]
    except (KeyError, TypeError, ValueError):
        return [float('nan')]*7


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--limit', type=int, default=1200)
    args = parser.parse_args()
    env = dotenv_values(Path('/home/h3c/project/python/scat-hermes-platform/.env'))
    batch = 'scat20161015_20161021'
    client = MongoClient(env['FLIGHT_MONGO_URI'], appname='readme-readonly-chart-types',
                         serverSelectionTimeoutMS=8000, socketTimeoutMS=120000)
    col = client[env.get('FLIGHT_MONGO_DB', 'flight_data')][env.get('SCAT_FLIGHTS_COLLECTION', 'scat_flights')]
    projection = {'_id': 0, 'source.external_id': 1, 'plots.time_of_track': 1,
                  'plots.I062/105': 1, 'plots.I062/136': 1,
                  'plots.I062/185': 1, 'plots.I062/220': 1}
    pools = {k: [] for k in ('scatter', 'histogram_ecdf', 'boxplot', 'correlation', 'rose', 'stacked_bar')}
    checked = 0
    scanned = 0
    for doc in col.find({'source.batch': batch}, projection).sort('source.external_id', 1).limit(args.limit).batch_size(12):
        scanned += 1
        full = np.array([numbers(p) for p in doc.get('plots', [])])
        for stride in (1, 2, 5, 10):
            width = 100*stride
            if len(full) < width:
                continue
            for start in sorted({0, (len(full)-width)//2, len(full)-width}):
                a = full[start:start+width:stride]
                if not np.isfinite(a).all() or np.any(np.diff(a[:, 0]) <= 0):
                    continue
                dt = np.diff(a[:, 0])
                if dt.max() > max(30, float(np.median(dt))*3):
                    continue
                if np.any(np.abs(a[:, 1])>90) or np.any(np.abs(a[:, 2])>180):
                    continue
                xy = np.column_stack([(a[:, 2]-a[:, 2].mean())*111.195*math.cos(math.radians(float(a[:, 1].mean()))),
                                      (a[:, 1]-a[:, 1].mean())*111.195])
                if np.max(np.linalg.norm(np.diff(xy, axis=0), axis=1)*1000/dt) > 380:
                    continue
                h, speed, vs = a[:, 3], np.hypot(a[:, 4], a[:, 5]), a[:, 6]
                if np.ptp(h)<100 or np.ptp(speed)<10:
                    continue
                checked += 1
                hhist = np.histogram(h, bins=5)[0]
                shist = np.histogram(speed, bins=10)[0]
                scatter = np.histogram2d(h, speed, bins=5)[0]
                heading = np.degrees(np.arctan2(a[:, 4], a[:, 5])) % 360
                rose = np.histogram(heading, bins=np.arange(0, 361, 30))[0]
                speed3 = np.histogram(speed, bins=3)[0]
                groups = np.minimum(((a[:, 0]-a[0, 0])/np.ptp(a[:, 0])*3).astype(int), 2)
                gcounts = np.bincount(groups, minlength=3)
                state = np.where(vs>.5, 0, np.where(vs<-.5, 2, 1))
                state_counts = np.bincount(state, minlength=3)
                grouped = np.array([np.bincount(state[groups==g], minlength=3) for g in range(3)])
                sbox = np.array([np.percentile(speed[groups==g], [0, 25, 50, 75, 100]) for g in range(3)])
                vbox = np.array([np.percentile(vs[groups==g], [0, 25, 50, 75, 100]) for g in range(3)])
                channels = a[:, [3, 4, 5, 6]]
                std = channels.std(axis=0)
                corr = np.corrcoef(channels.T) if np.all(std>0) else None
                stats = {'external_id': doc['source']['external_id'], 'start': int(start),
                         'limit': 100, 'every_nth': stride, 'returned': 100, 'total_points': len(full),
                         'duration_s': round(float(np.ptp(a[:, 0])), 2),
                         'median_gap_s': round(float(np.median(dt)), 2), 'max_gap_s': round(float(dt.max()), 2),
                         'height_range_m': np.round([h.min(), h.max()], 2).tolist(),
                         'speed_range_mps': np.round([speed.min(), speed.max()], 2).tolist(),
                         'speed_p05_p50_p95_mps': np.round(np.percentile(speed, [5, 50, 95]), 2).tolist(),
                         'height_5bin_counts': hhist.tolist(), 'speed_10bin_counts': shist.tolist(),
                         'scatter_5x5_occupied': int(np.count_nonzero(scatter)),
                         'scatter_5x5_max_fraction': float(scatter.max()/100),
                         'height_speed_pearson': round(float(np.corrcoef(h, speed)[0, 1]), 3),
                         'time_third_counts': gcounts.tolist(),
                         'speed_min_q1_median_q3_max_by_third': np.round(sbox, 2).tolist(),
                         'vertical_speed_min_q1_median_q3_max_by_third': np.round(vbox, 2).tolist(),
                         'direction_12sector_counts': rose.tolist(),
                         'speed_3bin_edges_mps': np.round(np.linspace(speed.min(), speed.max(), 4), 3).tolist(),
                         'speed_3bin_counts': speed3.tolist(),
                         'vertical_state_up_nearzero_down_counts': state_counts.tolist(),
                         'vertical_state_by_time_third': grouped.tolist(),
                         'channel_order': ['altitude_m', 'vx_mps', 'vy_mps', 'vertical_speed_mps'],
                         'channel_std': np.round(std, 3).tolist(),
                         'pearson_matrix': np.round(corr, 3).tolist() if corr is not None else None}
                scores = {}
                continuity = 1 if stride==1 else .95
                if np.count_nonzero(scatter)>=8 and scatter.max()<=30 and hhist.max()<=60 and shist.max()<=40:
                    scores['scatter'] = np.count_nonzero(scatter)/25*(1-scatter.max()/100)*continuity
                if np.count_nonzero(shist)>=8 and shist.max()<=25 and np.ptp(np.percentile(speed,[5,95]))>40:
                    scores['histogram_ecdf'] = (1-shist.max()/100)*min(float(np.ptp(speed))/100,1)*continuity
                if gcounts.min()>=25 and np.min(sbox[:, 3]-sbox[:, 1])>3:
                    scores['boxplot'] = min(float(np.ptp(sbox[:, 2]))/60,1)*min(float(np.min(sbox[:, 3]-sbox[:, 1]))/15,1)*continuity
                if corr is not None and np.all(std>np.array([100,5,5,.5])):
                    off = corr[np.triu_indices(4,1)]
                    if np.any(off>.25) and np.any(off<-.25) and np.any(np.abs(off)<.5):
                        scores['correlation'] = (1-float(np.mean(np.abs(off))))*continuity
                if np.count_nonzero(rose)>=6 and rose.max()<=30 and speed3.min()>=10:
                    scores['rose'] = np.count_nonzero(rose)/12*(1-rose.max()/100)*continuity
                if state_counts.min()>=10 and gcounts.min()>=25:
                    fractions = grouped/gcounts[:, None]
                    scores['stacked_bar'] = min(float(state_counts.min())/25,1)*float(np.max(np.ptp(fractions,axis=0)))*continuity
                for kind, score in scores.items():
                    pools[kind].append({'score': round(float(score),4), **stats})
        if scanned % 300==0:
            emit({'progress_flights': scanned, 'qualified_counts': {k:len(v) for k,v in pools.items()}})
    results = {}
    for kind, rows in pools.items():
        best, seen = [], set()
        for row in sorted(rows, key=lambda r:r['score'], reverse=True):
            if row['external_id'] not in seen:
                best.append(row); seen.add(row['external_id'])
            if len(best)==4:
                break
        results[kind] = best
    emit({'batch': batch, 'scanned_flights': scanned, 'checked_windows': checked,
          'qualified_counts': {k:len(v) for k,v in pools.items()}, 'results': results})
    client.close()


if __name__=='__main__':
    main()
