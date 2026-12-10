import React, { useState, useEffect, useRef, useCallback } from 'react';
import { createPortal } from 'react-dom';
import './BoundingBoxTool.css';

/*
 * Bounding-box overlay, rendered by VideoPlayer inside the zoom/pan container so it moves with the
 * picture. The canvas covers exactly the visible (letterboxed) video picture and its intrinsic size
 * is the proxy's pixel size, so canvas pixels == proxy pixels == source-video pixels (the proxy
 * picture is the source frame 1:1; the frame-number bar sits below it). Boxes are therefore stored
 * in source-video pixels (coordinate_space = 'source_pixels'), independent of window size and zoom.
 */
const BoundingBoxTool = ({
  videoRef,
  info,              // frame-info from the server (width/height = source frame; proxy_* = incl. bar)
  currentFrame,      // stamp-verified frame from the player
  paused,
  boxes,             // saved boxes for this video [{bbox_id, frame_index, x, y, width, height, part_label}]
  isActive,
  selectedLabel,
  onSave,            // async ({frame_index, x, y, width, height, part_label}) => void
  onDelete,          // async (bbox_id) => void
  paired = false,    // box saves create a contact (label + box)
}) => {
  const canvasRef = useRef(null);
  const [layout, setLayout] = useState(null);   // CSS px rect of the visible picture inside the zoom container
  const [drag, setDrag] = useState(null);       // {x0, y0, x1, y1} in source px
  const [modal, setModal] = useState(null);

  const srcW = info.width;
  const srcH = info.height;

  // ---- Track where the letterboxed picture is drawn ----
  const measure = useCallback(() => {
    const v = videoRef.current;
    if (!v || !v.videoWidth) return;
    const ew = v.offsetWidth, eh = v.offsetHeight;
    const s = Math.min(ew / v.videoWidth, eh / v.videoHeight);
    const cw = v.videoWidth * s, ch = v.videoHeight * s;
    setLayout({ left: v.offsetLeft + (ew - cw) / 2, top: v.offsetTop + (eh - ch) / 2, width: cw, height: ch });
  }, [videoRef]);

  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(v);
    v.addEventListener('loadedmetadata', measure);
    window.addEventListener('resize', measure);
    return () => {
      ro.disconnect();
      v.removeEventListener('loadedmetadata', measure);
      window.removeEventListener('resize', measure);
    };
  }, [videoRef, measure]);

  // ---- Mouse (client px) -> source px, correct under CSS zoom/pan transforms ----
  const toSource = (e) => {
    const c = canvasRef.current;
    const r = c.getBoundingClientRect();
    const x = (e.clientX - r.left) * (c.width / r.width);
    const y = (e.clientY - r.top) * (c.height / r.height);
    return { x: Math.min(Math.max(x, 0), srcW), y: Math.min(Math.max(y, 0), srcH) };
  };

  // ---- Draw ----
  useEffect(() => {
    const c = canvasRef.current;
    if (!c || !layout) return;
    const ctx = c.getContext('2d');
    ctx.clearRect(0, 0, c.width, c.height);
    const px = c.width / layout.width;           // source px per CSS px (keeps strokes ~2 CSS px)
    const drawBox = (b, color, label) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = 2 * px;
      ctx.strokeRect(b.x, b.y, b.width, b.height);
      if (label) {
        ctx.font = `${12 * px}px Arial`;
        const tw = ctx.measureText(label).width + 8 * px;
        const ty = b.y >= 16 * px ? b.y - 16 * px : b.y + b.height;
        ctx.fillStyle = color;
        ctx.fillRect(b.x, ty, tw, 16 * px);
        ctx.fillStyle = '#000';
        ctx.fillText(label, b.x + 4 * px, ty + 12 * px);
      }
    };
    boxes.filter(b => b.frame_index === currentFrame).forEach(b => drawBox(b, 'rgba(0,255,0,0.9)', b.part_label));
    if (drag) {
      drawBox({ x: Math.min(drag.x0, drag.x1), y: Math.min(drag.y0, drag.y1),
                width: Math.abs(drag.x1 - drag.x0), height: Math.abs(drag.y1 - drag.y0) }, '#ff3030', selectedLabel);
    }
  }, [boxes, currentFrame, drag, layout, selectedLabel]);

  const canDraw = isActive && !!selectedLabel && paused;

  const handleMouseDown = (e) => {
    if (e.button !== 0 || !canDraw) return;
    e.stopPropagation();   // don't start a zoom-pan drag
    e.preventDefault();
    const p = toSource(e);
    setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y });
  };

  const handleMouseMove = (e) => {
    if (!drag) return;
    e.stopPropagation();
    const p = toSource(e);
    setDrag(d => ({ ...d, x1: p.x, y1: p.y }));
  };

  const handleMouseUp = (e) => {
    if (!drag) return;
    e.stopPropagation();
    const p = toSource(e);
    const box = {
      x: Math.min(drag.x0, p.x), y: Math.min(drag.y0, p.y),
      width: Math.abs(p.x - drag.x0), height: Math.abs(p.y - drag.y0),
    };
    if (box.width < 2 || box.height < 2) {   // ignore clicks / slivers (source px)
      setDrag(null);
      return;
    }
    const round = (v) => Math.round(v * 100) / 100;
    setModal({
      type: 'save',
      data: { frame_index: currentFrame, part_label: selectedLabel,
              x: round(box.x), y: round(box.y), width: round(box.width), height: round(box.height) },
      message: `Save ${paired ? 'contact' : 'box'} "${selectedLabel}" at frame ${currentFrame}${paired ? ' (label + box)' : ''}? ` +
               `(${Math.round(box.width)}×${Math.round(box.height)} px at ${Math.round(box.x)}, ${Math.round(box.y)})`,
    });
  };

  const handleContextMenu = (e) => {
    e.preventDefault();
    if (!isActive) return;
    const p = toSource(e);
    const hit = boxes.find(b => b.frame_index === currentFrame &&
      p.x >= b.x && p.x <= b.x + b.width && p.y >= b.y && p.y <= b.y + b.height);
    if (hit) setModal({ type: 'delete', data: hit.bbox_id,
      message: hit.temporal_annotation_id
        ? `Delete contact "${hit.part_label}" at frame ${currentFrame} (label + box)?`
        : `Delete "${hit.part_label}" box at frame ${currentFrame}?` });
  };

  const confirm = async () => {
    const m = modal;
    setModal(null);
    setDrag(null);
    if (m.type === 'save') await onSave(m.data);
    else await onDelete(m.data);
  };

  // Enter confirms / Esc cancels the dialog; Esc also cancels a drag in progress
  useEffect(() => {
    if (!modal && !drag) return;
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); setModal(null); setDrag(null); }
      else if (e.key === 'Enter' && modal) { e.preventDefault(); e.stopImmediatePropagation(); confirm(); }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  });

  if (!layout) return null;
  return (
    <>
      <canvas
        ref={canvasRef}
        className="bbox-canvas"
        data-testid="bbox-canvas"
        width={info.proxy_width}
        height={info.proxy_height}
        style={{
          position: 'absolute', left: layout.left, top: layout.top, width: layout.width, height: layout.height,
          pointerEvents: isActive ? 'auto' : 'none', cursor: canDraw ? 'crosshair' : 'default', zIndex: 2,
        }}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
        onMouseLeave={() => drag && setDrag(null)}
        onContextMenu={handleContextMenu}
      />
      {modal && createPortal(
        <div className="bbox-modal-overlay" style={{ position: 'fixed', zIndex: 1000 }}>
          <div className="bbox-modal">
            <p>{modal.message}</p>
            <div className="bbox-modal-actions">
              <button className="bbox-modal-cancel" onClick={() => { setModal(null); setDrag(null); }}>Cancel</button>
              <button className={`bbox-modal-confirm ${modal.type === 'delete' ? 'danger' : ''}`} onClick={confirm}>
                {modal.type === 'save' ? 'Save' : 'Delete'}
              </button>
            </div>
          </div>
        </div>,
        document.body
      )}
    </>
  );
};

export default BoundingBoxTool;
