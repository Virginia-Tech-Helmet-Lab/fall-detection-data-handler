async ({ url, info, frames }) => {
    const BITS = 20;
    const fps = info.fps;
    const v = document.createElement('video');
    v.muted = true;
    v.preload = 'auto';
    v.src = url;
    document.body.appendChild(v);
    await new Promise((res, rej) => { v.onloadeddata = res; v.onerror = () => rej(new Error('load failed')); });
    const canvas = document.createElement('canvas');
    canvas.width = info.proxy_width; canvas.height = info.bar_height;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const readStamp = () => {
        const { height: contentH, bar_height: barH, barcode_cell: cell } = info;
        ctx.drawImage(v, 0, contentH, info.proxy_width, barH, 0, 0, info.proxy_width, barH);
        const yc = Math.floor(barH / 2), r = Math.max(1, Math.floor(cell / 4));
        let value = 0;
        for (let k = 0; k < BITS; k++) {
            const xc = cell + k * cell + Math.floor(cell / 2);
            const px = ctx.getImageData(xc - r, yc - r, 2 * r + 1, 2 * r + 1).data;
            let s = 0;
            for (let p = 0; p < px.length; p += 4) s += (px[p] + px[p + 1] + px[p + 2]) / 3;
            value = (value << 1) | (s / (px.length / 4) > 127 ? 1 : 0);
        }
        return value;
    };
    const presented = () => new Promise(res => v.requestVideoFrameCallback((_n, md) => res(md)));

    // 1. Paused seeks to frame midpoints (in shuffled order, incl. backwards jumps)
    const seek_errors = [];
    const order = [...frames].sort(() => Math.random() - 0.5);
    for (const i of order) {
        const p = presented();
        const timeout = new Promise(res => setTimeout(() => res(null), 3000));
        v.currentTime = (i + 0.5) / fps;
        let md = await Promise.race([p, timeout]);
        await new Promise(res => (v.seeking ? v.addEventListener('seeked', res, { once: true }) : res()));
        const stamp = readStamp();
        const fromClock = Math.floor((md ? md.mediaTime : v.currentTime) * fps + 1e-3);  // same formula as the app
        if (stamp !== i || fromClock !== i) seek_errors.push({ i, stamp, fromClock, rvfc: !!md });
    }

    // 2. Playback: every presented frame's mediaTime must agree with its stamp
    const play_errors = [];
    let play_checked = 0;
    for (const rate of [1, 0.25]) {
        v.currentTime = 0.5 / fps;
        await new Promise(res => v.addEventListener('seeked', res, { once: true }));
        v.playbackRate = rate;
        let running = true;
        const cb = (_n, md) => {
            if (!running) return;
            const stamp = readStamp();
            const f = Math.floor(md.mediaTime * fps + 1e-3);
            play_checked++;
            if (stamp !== f) play_errors.push({ rate, f, stamp, mediaTime: md.mediaTime });
            v.requestVideoFrameCallback(cb);
        };
        v.requestVideoFrameCallback(cb);
        await v.play();
        await new Promise(res => setTimeout(res, 2500));
        running = false;
        v.pause();
    }
    v.remove();
    return { seek_errors, play_errors, play_checked };
}
