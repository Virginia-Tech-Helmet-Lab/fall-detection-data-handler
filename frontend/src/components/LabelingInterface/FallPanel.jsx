import React, { useState, useEffect, forwardRef, useImperativeHandle } from 'react';
import { basePath } from '../../api/client';
import './FallPanel.css';

/*
 * Fall-centric labeling panel (projects whose labels include 'Fall' and contact labels).
 *
 * A video has zero or more falls. A fall starts at the moment of the slip and ends when the person is no
 * longer actively falling (not necessarily at rest); movement after that (rolling, repositioning, getting
 * up) is outside the fall. Contacts (label + box) always belong to the active fall and must lie inside it; the server
 * enforces this too. Body parts are buttons with anatomical LEFT/RIGHT wording; parts already
 * labeled in the active fall are marked. Picking a part arms box drawing on the video.
 */

const LR_PARTS = ['shoulder', 'elbow', 'hand', 'hip', 'knee'];

const post = async (url, body) => {
  const r = await fetch(`${basePath}${url}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
};

const FallPanel = forwardRef(({
  videoId, currentFrame, frameRate, nFrames, isPaused,
  temporalAnnotations, boundingBoxes, bodyParts,
  armedLabel, onArm, onDisarm, onChanged, onSeek, notify,
  videoNotes, videoFlagged, onSaveVideoMeta,
}, ref) => {
  const [annotatorName, setAnnotatorName] = useState(() => localStorage.getItem('annotator_name') || '');
  const [activeFallId, setActiveFallId] = useState(null);
  const [notes, setNotes] = useState('');
  const [busy, setBusy] = useState(false);
  const [noteDraft, setNoteDraft] = useState(videoNotes || '');
  const [noteSaved, setNoteSaved] = useState(false);
  const [flagLocal, setFlagLocal] = useState(!!videoFlagged);   // optimistic: reflects the click at once

  const me = annotatorName.trim();
  const falls = temporalAnnotations
    .filter(a => a.label === 'Fall' && (a.annotator_name || '') === me)
    .sort((a, b) => a.start_frame - b.start_frame);
  const membersOf = (fid) => temporalAnnotations
    .filter(a => a.fall_id === fid)
    .sort((a, b) => a.frame_index - b.frame_index);
  const openFall = falls.find(f => f.end_frame == null);
  const active = falls.find(f => f.annotation_id === activeFallId) || openFall || null;
  const activeMembers = active ? membersOf(active.annotation_id) : [];
  const noFall = temporalAnnotations.find(a => a.label === 'EXCLUDE_no_fall' && (a.annotator_name || '') === me);
  const boxed = new Set(boundingBoxes.map(b => b.temporal_annotation_id).filter(Boolean));
  // Labels outside every fall (e.g. from before falls were enforced, or left behind when a fall was deleted)
  const unattached = temporalAnnotations
    .filter(a => a.frame_index != null && a.fall_id == null && a.label !== 'EXCLUDE_no_fall' && (a.annotator_name || '') === me)
    .sort((a, b) => a.frame_index - b.frame_index);
  const containingFalls = (f) => falls.filter(x => f >= x.start_frame && f <= (x.end_frame ?? Infinity));

  // Where may the active fall's contacts go?
  const nextStart = active ? Math.min(...falls.filter(f => f.start_frame > active.start_frame).map(f => f.start_frame), Infinity) : Infinity;
  const activeEnd = active ? (active.end_frame != null ? active.end_frame : Math.min(nFrames - 1, nextStart - 1)) : -1;
  const inActive = active && currentFrame >= active.start_frame && currentFrame <= activeEnd;
  const insideSomeFall = falls.some(f => currentFrame >= f.start_frame && currentFrame <= (f.end_frame ?? Infinity));

  useEffect(() => { setActiveFallId(null); setNotes(''); setNoteDraft(videoNotes || ''); setNoteSaved(false); }, [videoId]);
  useEffect(() => { setNoteDraft(videoNotes || ''); }, [videoNotes]);
  useEffect(() => { setFlagLocal(!!videoFlagged); }, [videoFlagged, videoId]);

  const saveNote = async (patch) => {
    try {
      await onSaveVideoMeta(patch);
      setNoteSaved(true);
      setTimeout(() => setNoteSaved(false), 2000);
    } catch (e) {
      alert(`Could not save note: ${e.message}`);
      throw e;            // caller can roll back its optimistic state
    }
  };
  useEffect(() => { if (active && active.annotation_id !== activeFallId) setActiveFallId(active.annotation_id); },
    [active?.annotation_id]);

  useImperativeHandle(ref, () => ({
    // Protocol: a contact is only labeled when the rater is certain, so no per-contact certainty is recorded.
    getContactMeta: () => ({ confidence: 'certain', notes: notes.trim() || null, fall_id: active?.annotation_id ?? null }),
    contactSaved: () => { setNotes(''); },
  }));

  const guard = () => {
    if (!me) { alert('Enter your annotator name first'); return false; }
    if (!isPaused) { alert('Pause first'); return false; }
    return true;
  };

  const run = async (fn) => {
    setBusy(true);
    try { await fn(); await onChanged(); }
    catch (e) { alert(e.message); }
    finally { setBusy(false); }
  };

  const startFall = () => guard() && run(async () => {
    const f = await post('/api/falls', { video_id: videoId, start_frame: currentFrame, annotator_name: me });
    setActiveFallId(f.annotation_id);
    if (f.snapped_from != null) notify(`Fall start moved to frame ${f.start_frame}, the first frame of that picture (you were on ${f.snapped_from}).`);
  });

  const endFall = () => guard() && run(async () => {
    if (activeMembers.length === 0) {
      if (!window.confirm('No contacts labeled in this fall.\n\nMark it "contacts not visible" and end it here?')) return;
      await post('/api/annotations', { video_id: videoId, label: 'EXCLUDE_contact_not_visible', frame_index: currentFrame,
                                        fall_id: active.annotation_id, annotator_name: me });
    }
    await post(`/api/falls/${active.annotation_id}/bounds`, { end_frame: currentFrame });
    onDisarm();
  });

  const setBound = (which) => guard() && run(async () => {
    await post(`/api/falls/${active.annotation_id}/bounds`, { [which]: currentFrame });
  });

  const deleteAnn = (a, what) => {
    if (!window.confirm(`Delete ${what}?`)) return;
    run(async () => {
      const r = await fetch(`${basePath}/api/annotations/${a.annotation_id}`, { method: 'DELETE' });
      if (!r.ok) throw new Error((await r.json()).detail);
      if (a.annotation_id === activeFallId) setActiveFallId(null);
    });
  };

  const pickPart = (part) => {
    if (!guard()) return;
    if (!active) { alert('Start a fall first (at its onset frame).'); return; }
    if (!inActive) { alert(`Frame ${currentFrame} is outside the active fall (${active.start_frame}–${active.end_frame ?? 'open'}).`); return; }
    const dup = activeMembers.find(m => m.label === part);
    if (dup && !window.confirm(`${part} is already labeled in this fall (frame ${dup.frame_index}).\n\nAdd another ${part} contact?`)) return;
    onArm(part);
  };

  const saveWithoutBox = () => guard() && run(async () => {
    const part = armedLabel;
    if (!window.confirm(`Save "${part}" at frame ${currentFrame} WITHOUT a box?\n\nOnly if the body part is not visible.`)) return;
    const a = await post('/api/annotations', { video_id: videoId, label: part, frame_index: currentFrame, fall_id: active.annotation_id,
                                                annotator_name: me, notes: notes.trim() || null });
    onDisarm();
    setNotes('');
    if (a.snapped_from != null) { notify(`Moved to frame ${a.frame_index}, the first frame of that picture (you were on ${a.snapped_from}).`); onSeek(a.frame_index); }
  });

  const markNoFall = () => guard() && run(async () => {
    await post('/api/annotations', { video_id: videoId, label: 'EXCLUDE_no_fall', frame_index: 0, annotator_name: me });
  });

  const PartButton = ({ part, text }) => {
    const done = activeMembers.filter(m => m.label === part);
    return (
      <button
        className={`part-btn ${armedLabel === part ? 'armed' : ''} ${done.length ? 'done' : ''}`}
        disabled={busy || !active}
        onClick={() => pickPart(part)}
        title={done.length ? `Labeled at frame ${done.map(d => d.frame_index).join(', ')}` : ''}
      >
        {text}{done.length ? <span className="part-done"> ✓ {done.map(d => d.frame_index).join(', ')}</span> : null}
      </button>
    );
  };

  return (
    <div className="fall-panel">
      <div className="annotator-name-section">
        <label>Annotator:</label>
        <input type="text" value={annotatorName} className="annotator-name-input"
               placeholder="Your name (signs your labels)"
               onChange={(e) => { setAnnotatorName(e.target.value); localStorage.setItem('annotator_name', e.target.value); }} />
      </div>

      {unattached.length > 0 && (
        <section className="unattached">
          <h3>⚠ Labels outside every fall ({unattached.length})</h3>
          <p className="muted">Extend or add the fall that contains them, then attach, or delete them.</p>
          <ul className="contact-list">
            {unattached.map(u => (
              <li key={u.annotation_id}>
                <button className="link" onClick={() => onSeek(u.frame_index)}>{u.frame_index}</button> {u.label}
                {boxed.has(u.annotation_id) ? ' ▣' : ''}
                {containingFalls(u.frame_index).map(f => (
                  <button key={f.annotation_id} className="link attach" disabled={busy}
                          onClick={() => run(async () => { await post(`/api/annotations/${u.annotation_id}/attach?fall_id=${f.annotation_id}`, {}); })}>
                    attach to Fall {falls.indexOf(f) + 1}
                  </button>
                ))}
                <button className="x" onClick={() => deleteAnn(u, `${u.label} at frame ${u.frame_index} (label + box)`)}>✕</button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section>
        <h3>Falls in this video</h3>
        {falls.length === 0 && !noFall && <p className="muted">None yet. Go to the moment of the slip (the initiating event) and start the fall there.</p>}
        <ul className="fall-list">
          {falls.map((f, i) => {
            const n = membersOf(f.annotation_id).filter(m => !m.label.startsWith('EXCLUDE')).length;
            const nv = membersOf(f.annotation_id).some(m => m.label === 'EXCLUDE_contact_not_visible');
            return (
              <li key={f.annotation_id} className={active?.annotation_id === f.annotation_id ? 'active' : ''}
                  onClick={() => setActiveFallId(f.annotation_id)}>
                <span className="fall-name">Fall {i + 1}</span>
                <button className="link" onClick={(e) => { e.stopPropagation(); onSeek(f.start_frame); }}>{f.start_frame}</button>
                {' → '}
                {f.end_frame != null
                  ? <button className="link" onClick={(e) => { e.stopPropagation(); onSeek(f.end_frame); }}>{f.end_frame}</button>
                  : <span className="open">open</span>}
                <span className="muted"> · {n} contact{n === 1 ? '' : 's'}{nv ? ' · not visible' : ''}</span>
                <button className="x" title="Delete fall and its contacts" onClick={(e) => { e.stopPropagation(); deleteAnn(f, `Fall ${i + 1} and all its contacts`); }}>✕</button>
              </li>
            );
          })}
        </ul>
        {noFall && (
          <p className="no-fall">Marked: no fall in this video <button className="x" onClick={() => deleteAnn(noFall, '"no fall" mark')}>✕</button></p>
        )}
        <div className="fall-actions">
          <button className="primary" disabled={busy || !!openFall || insideSomeFall || !!noFall} onClick={startFall}
                  title={openFall ? 'End the open fall first' : insideSomeFall ? 'This frame is inside an existing fall' : ''}>
            Start fall at frame {currentFrame}
          </button>
          <button className="primary" disabled={busy || !openFall || !active || active.end_frame != null ||
                    currentFrame < Math.max(active?.start_frame ?? 0, ...activeMembers.map(m => m.frame_index))}
                  onClick={endFall}
                  title="First frame where the person is no longer actively falling (not necessarily at rest)">
            End fall at frame {currentFrame}
          </button>
        </div>
        {active && (
          <div className="fall-edit muted">
            Adjust active fall: <button className="link" disabled={busy} onClick={() => setBound('start_frame')}>set start here</button>
            {active.end_frame != null && <> · <button className="link" disabled={busy} onClick={() => setBound('end_frame')}>set end here</button></>}
          </div>
        )}
        {falls.length === 0 && !noFall && (
          <button className="secondary" disabled={busy} onClick={markNoFall}>No fall in this video</button>
        )}
      </section>

      <section className={active ? '' : 'disabled'}>
        <h3>Contacts {active ? `— Fall ${falls.indexOf(active) + 1}` : ''}</h3>
        {!active && <p className="muted">Start a fall to label its contacts.</p>}
        {active && !inActive && <p className="warn">Frame {currentFrame} is outside this fall ({active.start_frame}–{active.end_frame ?? 'open'}).</p>}
        <div className="part-grid">
          <div className="part-row center"><PartButton part="head" text="Head" /></div>
          <div className="part-head"><span>Subject's LEFT</span><span>Subject's RIGHT</span></div>
          {LR_PARTS.map(p => (
            <div className="part-row" key={p}>
              <PartButton part={`left_${p}`} text={`L ${p}`} />
              <PartButton part={`right_${p}`} text={`R ${p}`} />
            </div>
          ))}
          <div className="part-row">
            {bodyParts.includes('back') && <PartButton part="back" text="Back" />}
            {bodyParts.includes('other_contact') && <PartButton part="other_contact" text="Other contact" />}
          </div>
        </div>
        <input type="text" value={notes} onChange={(e) => setNotes(e.target.value)} className="annotator-name-input"
               placeholder="Notes for the next contact (optional)" />
        {armedLabel && (
          <div className="armed-box">
            Drag a tight box around <strong>{armedLabel}</strong> on frame {currentFrame}, then <kbd>Enter</kbd>.
            <kbd>Esc</kbd> cancels.
            <div className="armed-actions">
              <button className="secondary" disabled={busy} onClick={saveWithoutBox}>Contact certain but part hidden: save without box</button>
              <button className="link" onClick={onDisarm}>cancel</button>
            </div>
          </div>
        )}
        {active && activeMembers.length > 0 && (
          <ul className="contact-list">
            {activeMembers.map(m => (
              <li key={m.annotation_id}>
                <button className="link" onClick={() => onSeek(m.frame_index)}>{m.frame_index}</button>
                {' '}{m.label}
                {m.label.startsWith('EXCLUDE') ? '' : boxed.has(m.annotation_id) ? ' ▣' : ' (no box)'}

                {m.snapped_from != null ? <span className="muted"> · moved from {m.snapped_from}</span> : null}
                <button className="x" onClick={() => deleteAnn(m, `${m.label} at frame ${m.frame_index} (label + box)`)}>✕</button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="video-note">
        <h3>Note about this video {videoFlagged ? <span className="flagged-chip">⚑ flagged</span> : null}</h3>
        <textarea
          value={noteDraft}
          onChange={(e) => setNoteDraft(e.target.value)}
          onBlur={() => (noteDraft !== (videoNotes || '')) && saveNote({ notes: noteDraft })}
          placeholder="e.g. fell only to their knees — keep or exclude?"
          rows={2}
        />
        <div className="note-actions">
          <span className="flag-toggle">
            <input id="flag-for-review" type="checkbox" checked={flagLocal}
                   onChange={(e) => {
                     const want = e.target.checked;
                     setFlagLocal(want);                                  // instant feedback
                     saveNote({ flagged: want, notes: noteDraft }).catch(() => setFlagLocal(!want));
                   }} />
            <label htmlFor="flag-for-review">Flag for review (revisit before analysis)</label>
          </span>
          <span className="muted">{noteSaved ? 'saved' : noteDraft !== (videoNotes || '') ? 'unsaved' : ''}</span>
        </div>
      </section>

      <p className="muted protocol-note">
        Fall = slip → no longer actively falling. Contacts after that (rolling over, repositioning,
        getting up) are not fall impacts.
      </p>
      <p className="keys muted">
        <kbd>[</kbd>/<kbd>]</kbd> previous/next new picture · <kbd>←</kbd>/<kbd>→</kbd> ±1 frame · <kbd>↑</kbd>/<kbd>↓</kbd> ±10
      </p>
    </div>
  );
});

export default FallPanel;
