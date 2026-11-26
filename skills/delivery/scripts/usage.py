#!/usr/bin/env python3
"""Token use per session for one issue, across Codex, Claude and OpenCode.

Each session belongs to the first issue ID in its working directory, else the
first one in its first few user messages. A subagent or Codex child thread with
no ID of its own follows its parent.
Usage: usage.py ISSUE-ID [--days N], or usage.py --session SESSION-ID
"""
import argparse
import glob
import json
import os
import re
import sqlite3
import time

FIRST_MESSAGES = 5


def issue_of(where, texts, prefix):
    pattern = re.compile(rf'\b({re.escape(prefix)}-\d+)\b')
    for t in [where] + texts:
        m = pattern.search(t.lower())
        if m:
            return m.group(1)
    return None


def lines(path):
    with open(path, errors='replace') as f:
        for line in f:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def codex(path, prefix):
    meta, models, last, texts = {}, [], None, []
    for e in lines(path):
        t, p = e.get('type'), e.get('payload') or {}
        if t == 'session_meta':
            meta = p
        elif t == 'turn_context':
            if p.get('model') and p['model'] not in models:
                models.append(p['model'])
        elif t == 'event_msg' and p.get('type') == 'token_count' and p.get('info'):
            last = p['info'].get('total_token_usage')
        elif t == 'response_item' and p.get('role') == 'user' and len(texts) < FIRST_MESSAGES:
            txt = ' '.join(c.get('text', '') for c in p.get('content', []) if isinstance(c, dict)).strip()
            if txt and not txt.startswith(('<', '#')):
                texts.append(txt.lower())
    if not last or not last['input_tokens']:
        return None
    src = meta.get('source')
    parent = src.get('subagent', {}).get('thread_spawn', {}).get('parent_thread_id') if isinstance(src, dict) else None
    total, cached = last['input_tokens'], last.get('cached_input_tokens', 0)
    return dict(id=meta.get('id', ''), parent=parent, cli='codex', model='>'.join(models),
                issue=issue_of(meta.get('cwd', ''), texts, prefix),
                start=meta.get('timestamp', '')[:16], input=total, fresh=total - cached,
                output=last['output_tokens'])


def claude(path, prefix):
    seen, models, start, texts = set(), [], None, []
    total = fresh = out = 0
    for e in lines(path):
        start = start or e.get('timestamp')
        m = e.get('message') or {}
        if e.get('type') == 'user' and isinstance(m.get('content'), str) and len(texts) < FIRST_MESSAGES:
            if not m['content'].startswith('<'):
                texts.append(m['content'].lower())
        if e.get('type') == 'assistant' and m.get('usage') and m.get('id') not in seen:
            seen.add(m['id'])
            u = m['usage']
            if m.get('model') and m['model'] not in models:
                models.append(m['model'])
            new = u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0)
            fresh += new
            total += new + u.get('cache_read_input_tokens', 0)
            out += u.get('output_tokens', 0)
    if not total:
        return None
    sub = '/subagents/' in path
    parent = path.split('/subagents/')[0].rsplit('/', 1)[-1] if sub else None
    sid = os.path.basename(path)[:-6]
    return dict(id=sid, parent=parent, cli='claude', model='>'.join(models),
                issue=issue_of(path.split('/projects/')[-1].split('/')[0], texts, prefix),
                start=(start or '')[:16], input=total, fresh=fresh, output=out)


def opencode(home, since, prefix):
    db = f'{home}/.local/share/opencode/opencode.db'
    if not os.path.exists(db):
        return []
    con = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
    q = """select id, parent_id, directory, title, json_extract(model, '$.id'), time_created,
                  tokens_input, tokens_cache_read, tokens_cache_write, tokens_output
           from session_v2 where time_created >= ?"""
    rows = []
    for sid, parent, d, title, model, t, i, rd, wr, o in con.execute(q, (int(since * 1000),)):
        total = (i or 0) + (rd or 0) + (wr or 0)
        if total:
            rows.append(dict(id=sid, parent=parent, cli='opencode', model=model or '',
                             issue=issue_of(d or '', [title or ''], prefix),
                             start=time.strftime('%Y-%m-%dT%H:%M', time.gmtime(t / 1000)),
                             input=total, fresh=(i or 0) + (wr or 0), output=o or 0))
    return rows


def handoffs(session):
    import csv
    import sys
    from pathlib import Path
    from uuid import UUID

    try:
        session = str(UUID(session))
    except ValueError:
        raise SystemExit("Expected a Codex coordinator session UUID.")
    paths = list((Path.home() / '.codex/sessions').rglob(f'rollout-*-{session}.jsonl'))
    if len(paths) != 1:
        raise SystemExit(f"Expected one coordinator transcript for {session}, found {len(paths)}.")

    rows = []
    totals = (0, 0, 0)
    start = totals
    label = 'session start'
    stamp = ''
    for event in lines(paths[0]):
        data = event.get('payload') or {}
        if event['type'] == 'response_item' and data.get('role') == 'user':
            body = '\n'.join(item.get('text', '') for item in data.get('content', []))
            header, _, rest = body.partition('\n')
            if totals != start:
                rows.append((stamp, label, *(v - b for v, b in zip(totals, start))))
            label = 'other input'
            if header.startswith('──── From:') and '(worker_done)' in header:
                subject = rest.partition('\n')[0].removeprefix('Subject:').strip()
                label = 'worker_done ' + subject
            start, stamp = totals, event['timestamp']
        elif event['type'] == 'event_msg' and data.get('type') == 'token_count':
            usage = (data.get('info') or {}).get('total_token_usage')
            if usage:
                cached = usage.get('cached_input_tokens', 0)
                current = (usage['input_tokens'] - cached, cached, usage['output_tokens'])
                if any(v < b for v, b in zip(current, totals)):
                    raise SystemExit("Coordinator counters decreased; inspect the transcript before attribution.")
                totals = current
    if not any(totals):
        raise SystemExit("No coordinator usage counters found.")
    rows.append((stamp, label, *(v - b for v, b in zip(totals, start))))
    writer = csv.writer(sys.stdout)
    writer.writerow(('input_at', 'trigger', 'fresh_input', 'cached_input', 'output'))
    writer.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    target = ap.add_mutually_exclusive_group(required=True)
    target.add_argument('issue', nargs='?')
    target.add_argument('--session', help='report one exact session ID, for example a shared batch supervisor')
    ap.add_argument('--days', type=int, default=7, help='look at transcripts modified in the last N days')
    target.add_argument('--handoffs', metavar='SESSION-ID', help='emit Codex coordinator usage by incoming message as CSV')
    a = ap.parse_args()
    if a.handoffs:
        return handoffs(a.handoffs)
    key, since, home = (a.issue or '').lower(), time.time() - a.days * 86400, os.path.expanduser('~')

    prefix = key.rsplit('-', 1)[0]
    sources = [(codex, f) for f in glob.glob(f'{home}/.codex/sessions/**/rollout-*.jsonl', recursive=True)]
    sources += [(claude, f) for f in glob.glob(f'{home}/.claude/projects/**/*.jsonl', recursive=True)]
    rows = [r for fn, f in sources if os.path.getmtime(f) >= since for r in [fn(f, prefix)] if r]
    rows += opencode(home, since, prefix)
    if not rows:
        raise SystemExit(f'no transcripts in the last {a.days} days')

    if a.session:
        selected = [r for r in rows if r['id'] == a.session]
    else:
        ids = {r['id'] for r in rows if r['issue'] == key}
        for _ in range(3):  # children of children
            ids |= {r['id'] for r in rows if r['parent'] in ids and r['issue'] in (None, key)}
        selected = [r for r in rows if r['id'] in ids]
    rows = sorted(selected, key=lambda r: r['start'])
    if not rows:
        raise SystemExit(f'no usage found for {a.session or a.issue} in the selected period')

    print(f"{'cli':8} {'start':16} {'model':22} {'session':10} {'input':>8} {'fresh':>7} {'output':>7}")
    for r in rows:
        tag = r['id'][-8:] + ('*' if r['parent'] else '')
        print(f"{r['cli']:8} {r['start']:16} {r['model'][:22]:22} {tag:10} "
              f"{r['input']/1e6:7.2f}M {r['fresh']/1e6:6.2f}M {r['output']/1e3:6.0f}k")
    by = {}
    for r in rows:
        b = by.setdefault(r['model'], [0, 0, 0])
        b[0] += r['input']; b[1] += r['fresh']; b[2] += r['output']
    print('\nby model:')
    for m, (i, f, o) in sorted(by.items(), key=lambda kv: -kv[1][0]):
        print(f"  {str(m):24} input={i/1e6:.2f}M fresh={f/1e6:.2f}M output={o/1e3:.0f}k")
    print(f"total: {len(rows)} sessions, input={sum(r['input'] for r in rows)/1e6:.2f}M "
          f"fresh={sum(r['fresh'] for r in rows)/1e6:.2f}M output={sum(r['output'] for r in rows)/1e3:.0f}k "
          "(* = subagent or child thread; fresh = uncached input plus cache writes)")


if __name__ == '__main__':
    main()
