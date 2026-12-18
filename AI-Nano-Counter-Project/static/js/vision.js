(() => {
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const mobile = window.matchMedia("(max-width: 680px)").matches;
    const tablet = window.matchMedia("(max-width: 1024px)").matches;
    const desktopPointer = window.matchMedia("(pointer: fine)").matches && !mobile && !document.body.classList.contains("public-page");
    const dpr = Math.min(window.devicePixelRatio || 1, mobile ? 1 : 1.5);
    const hardware = navigator.hardwareConcurrency || 4;
    const quality = mobile ? .45 : tablet || hardware <= 4 ? .7 : 1;
    const state = { targetX: 0, targetY: 0, mouseX: 0, mouseY: 0, targetScroll: 0, scroll: 0, cursorX: -100, cursorY: -100 };
    const worldCanvas = document.getElementById("world-canvas");
    const contextFor = (canvas) => canvas && canvas.getContext("2d", { alpha: true, desynchronized: true });

    const resizeCanvas = (canvas, context) => {
        if (!canvas || !context) return { width: 0, height: 0 };
        const host = canvas.parentElement;
        const width = canvas === worldCanvas ? innerWidth : host.clientWidth;
        const height = canvas === worldCanvas ? innerHeight : host.clientHeight;
        canvas.width = Math.max(1, Math.floor(width * dpr));
        canvas.height = Math.max(1, Math.floor(height * dpr));
        canvas.style.width = `${width}px`;
        canvas.style.height = `${height}px`;
        context.setTransform(dpr, 0, 0, dpr, 0, 0);
        return { width, height };
    };

    const scenes = [...document.querySelectorAll(".vision-canvas")].map((canvas) => {
        const context = contextFor(canvas);
        const points = [];
        const count = Math.max(12, Math.floor((mobile ? 18 : 38) * quality));
        for (let index = 0; index < count; index += 1) {
            points.push({ angle: (index / count) * Math.PI * 2, radius: .18 + (index % 5) * .055, speed: .00025 + (index % 4) * .00007 });
        }
        return { canvas, context, size: resizeCanvas(canvas, context), points };
    });

    const makeParticles = (count) => Array.from({ length: count }, (_, index) => ({
        x: ((index * 47 + 17) % 997) / 997,
        y: ((index * 83 + 31) % 991) / 991,
        z: ((index * 59 + 7) % 983) / 983,
        phase: index * .618,
        speed: .000018 + (index % 7) * .000004,
        size: 0.45 + (index % 5) * .28
    }));
    const particles = makeParticles(Math.floor((mobile ? 90 : 270) * quality));
    const nodes = makeParticles(Math.floor((mobile ? 20 : 48) * quality));
    const neuralLinks = nodes.flatMap((_, index) => [
        { from: index, to: (index + 1) % nodes.length },
        { from: index, to: (index + 7) % nodes.length }
    ]).filter((link, index) => index % 2 === 0);
    const streams = Array.from({ length: mobile ? 4 : 9 }, (_, index) => ({ x: .08 + index * .11, phase: index * 1.7, speed: .00012 + index * .000015 }));
    const rings = [
        { radius: .22, tilt: .14, speed: .00020, alpha: .48, color: "45,224,194" },
        { radius: .29, tilt: 1.02, speed: -.00015, alpha: .32, color: "140,124,240" },
        { radius: .37, tilt: -.45, speed: .00010, alpha: .25, color: "45,224,194" },
        { radius: .46, tilt: .72, speed: -.000075, alpha: .18, color: "201,211,219" },
        { radius: .56, tilt: -.2, speed: .00005, alpha: .12, color: "140,124,240" }
    ];
    const scanWaves = [0, .33, .66];
    const worldContext = contextFor(worldCanvas);
    const world = { context: worldContext, size: resizeCanvas(worldCanvas, worldContext) };
    const cards = [...document.querySelectorAll(".tool-card, .capability-card, .metric-panel, .dashboard-metric, .panel")]
        .filter((card) => !card.closest(".camera-container") && !card.classList.contains("command-panel"))
        .map((card) => ({ element: card, x: 0, y: 0, targetX: 0, targetY: 0, bounds: null }));
    const cursor = desktopPointer ? document.createElement("span") : null;
    if (cursor) { cursor.className = "cursor-orb"; document.body.classList.add("has-cursor"); document.body.appendChild(cursor); }

    document.addEventListener("pointermove", (event) => {
        state.targetX = event.clientX / innerWidth - .5;
        state.targetY = event.clientY / innerHeight - .5;
        state.cursorX = event.clientX;
        state.cursorY = event.clientY;
    }, { passive: true });
    cards.forEach((card) => {
        card.element.addEventListener("pointerenter", () => { card.bounds = card.element.getBoundingClientRect(); });
        card.element.addEventListener("pointermove", (event) => {
            if (!card.bounds) return;
            card.targetX = ((event.clientY - card.bounds.top) / card.bounds.height - .5) * -4;
            card.targetY = ((event.clientX - card.bounds.left) / card.bounds.width - .5) * 4;
        }, { passive: true });
        card.element.addEventListener("pointerleave", () => { card.targetX = 0; card.targetY = 0; card.bounds = null; });
    });
    document.addEventListener("pointerover", (event) => { if (cursor && event.target.closest("a, button, input, .tool-card, .capability-card")) cursor.classList.add("is-hovering"); }, { passive: true });
    document.addEventListener("pointerout", (event) => { if (cursor && event.target.closest("a, button, input, .tool-card, .capability-card")) cursor.classList.remove("is-hovering"); }, { passive: true });
    document.addEventListener("scroll", () => { state.targetScroll = scrollY; }, { passive: true });
    window.addEventListener("resize", () => { scenes.forEach((item) => { item.size = resizeCanvas(item.canvas, item.context); }); world.size = resizeCanvas(worldCanvas, world.context); }, { passive: true });

    const drawGrid = (context, width, height, horizon, time) => {
        const travel = reducedMotion ? 0 : (time * .022) % 54;
        context.strokeStyle = "rgba(45,224,194,.075)";
        context.lineWidth = 1;
        for (let index = 0; index < 14; index += 1) {
            const depth = (Math.pow(index / 14, 1.75) * (height - horizon + 90) + travel) % (height - horizon + 90);
            const y = horizon + depth;
            context.beginPath(); context.moveTo(0, y); context.lineTo(width, y); context.stroke();
        }
        for (let index = -15; index <= 15; index += 1) {
            const bottomX = width / 2 + index * width * .075 + state.mouseX * 18;
            context.beginPath(); context.moveTo(width / 2 + state.mouseX * 9, horizon); context.lineTo(bottomX, height); context.stroke();
        }
    };

    const drawParticles = (context, width, height, time) => {
        particles.forEach((particle) => {
            const drift = reducedMotion ? 0 : Math.sin(time * particle.speed + particle.phase) * 10;
            const depth = (particle.z + (reducedMotion ? 0 : time * particle.speed)) % 1;
            const perspective = .35 + depth * .95;
            const x = particle.x * width + state.mouseX * perspective * -28;
            const y = particle.y * height + drift + state.mouseY * perspective * -20;
            const alpha = .06 + depth * .28;
            context.fillStyle = particle.z > .62 ? `rgba(45,224,194,${alpha})` : `rgba(140,124,240,${alpha * .8})`;
            context.beginPath(); context.arc(x, y, particle.size * perspective, 0, Math.PI * 2); context.fill();
        });
    };

    const drawNeuralNetwork = (context, width, height, time, centerX, centerY) => {
        const positions = nodes.map((node) => ({
            x: node.x * width + Math.sin(time * .00015 + node.phase) * 16 + state.mouseX * node.z * -24,
            y: node.y * height + Math.cos(time * .00018 + node.phase) * 12 + state.mouseY * node.z * -18,
            depth: node.z
        }));
        neuralLinks.forEach((link, index) => {
            const from = positions[link.from]; const to = positions[link.to];
            const pulse = reducedMotion ? .1 : .08 + Math.max(0, Math.sin(time * .0012 + index) * .06);
            context.strokeStyle = `rgba(140,124,240,${pulse})`;
            context.beginPath(); context.moveTo(from.x, from.y); context.lineTo(to.x, to.y); context.stroke();
        });
        positions.forEach((point, index) => {
            const pulse = reducedMotion ? 1 : 1 + Math.max(0, Math.sin(time * .002 + index) * .65);
            context.fillStyle = point.depth > .58 ? "rgba(45,224,194,.62)" : "rgba(140,124,240,.48)";
            context.beginPath(); context.arc(point.x, point.y, point.depth * 1.4 * pulse, 0, Math.PI * 2); context.fill();
        });
        context.strokeStyle = "rgba(45,224,194,.08)";
        context.beginPath(); context.moveTo(centerX, centerY); context.lineTo(width * .12, height * .82); context.stroke();
    };

    const drawStreams = (context, width, height, time) => {
        streams.forEach((stream) => {
            const progress = reducedMotion ? .5 : (time * stream.speed + stream.phase) % 1;
            const x = stream.x * width + state.mouseX * 12;
            const y = progress * height;
            context.strokeStyle = "rgba(45,224,194,.12)";
            context.beginPath(); context.moveTo(x, y - 34); context.lineTo(x, y + 8); context.stroke();
            context.fillStyle = "rgba(45,224,194,.55)";
            context.fillRect(x - 1, y, 2, 3);
        });
    };

    const drawCore = (context, width, height, time) => {
        const isHome = document.body.classList.contains("public-page");
        const isAuth = document.body.classList.contains("auth-page");
        const centerX = width * (isHome ? .68 : isAuth ? .28 : .52) + state.mouseX * 20;
        const centerY = height * .48 + state.mouseY * 14 - state.scroll * .008;
        const scale = Math.min(width, height) * (mobile ? .16 : .23);
        const breath = 1 + (reducedMotion ? 0 : Math.sin(time * .0011) * .035);
        const aura = context.createRadialGradient(centerX, centerY, 0, centerX, centerY, scale * 1.85);
        aura.addColorStop(0, "rgba(45,224,194,.16)"); aura.addColorStop(.28, "rgba(140,124,240,.08)"); aura.addColorStop(1, "rgba(0,0,0,0)");
        context.fillStyle = aura; context.beginPath(); context.arc(centerX, centerY, scale * 1.85, 0, Math.PI * 2); context.fill();
        rings.forEach((ring, index) => {
            context.save(); context.translate(centerX, centerY); context.rotate(ring.tilt + (reducedMotion ? 0 : time * ring.speed)); context.scale(1, .34 + index * .05); context.strokeStyle = `rgba(${ring.color},${ring.alpha})`; context.lineWidth = index === 0 ? 1.5 : 1; context.setLineDash(index % 2 ? [4, 9] : []); context.beginPath(); context.ellipse(0, 0, scale * ring.radius * breath, scale * ring.radius, 0, 0, Math.PI * 2); context.stroke(); context.restore();
        });
        scanWaves.forEach((offset) => {
            const phase = reducedMotion ? offset : (time * .00006 + offset) % 1;
            const radius = scale * (.32 + phase * 1.4);
            context.strokeStyle = `rgba(45,224,194,${(1 - phase) * .2})`; context.lineWidth = 1; context.beginPath(); context.arc(centerX, centerY, radius, 0, Math.PI * 2); context.stroke();
        });
        context.save(); context.translate(centerX, centerY); context.rotate(reducedMotion ? 0 : time * .00024); context.strokeStyle = "rgba(201,211,219,.28)"; context.lineWidth = 1; context.beginPath();
        for (let index = 0; index < 8; index += 1) { const angle = (index / 8) * Math.PI * 2; const x = Math.cos(angle) * scale * .48; const y = Math.sin(angle) * scale * .48; index === 0 ? context.moveTo(x, y) : context.lineTo(x, y); } context.closePath(); context.stroke(); context.restore();
        const core = context.createRadialGradient(centerX - scale * .22, centerY - scale * .25, 2, centerX, centerY, scale * .42);
        core.addColorStop(0, "rgba(237,241,244,.95)"); core.addColorStop(.16, "rgba(45,224,194,.88)"); core.addColorStop(.52, "rgba(45,224,194,.24)"); core.addColorStop(1, "rgba(10,14,19,0)");
        context.fillStyle = core; context.beginPath(); context.arc(centerX, centerY, scale * .42 * breath, 0, Math.PI * 2); context.fill();
        context.strokeStyle = "rgba(45,224,194,.72)"; context.beginPath(); context.arc(centerX, centerY, scale * .14, 0, Math.PI * 2); context.stroke();
        context.fillStyle = "rgba(237,241,244,.75)"; context.beginPath(); context.arc(centerX, centerY, 2.5, 0, Math.PI * 2); context.fill();
        for (let index = 0; index < 6; index += 1) { const angle = time * .00035 * (index % 2 ? -1 : 1) + index; const x = centerX + Math.cos(angle) * scale * (.58 + (index % 2) * .16); const y = centerY + Math.sin(angle) * scale * (.35 + (index % 3) * .06); context.fillStyle = index % 2 ? "rgba(140,124,240,.75)" : "rgba(45,224,194,.8)"; context.fillRect(x - 1.5, y - 1.5, 3, 3); }
    };

    const drawWorld = (time) => {
        const { context, size } = world;
        if (!context) return;
        const { width, height } = size;
        context.clearRect(0, 0, width, height);
        const horizon = height * .62 + state.mouseY * 10;
        const atmosphere = context.createRadialGradient(width * (.52 + state.mouseX * .08), height * .32, 0, width * .5, height * .4, width * .86);
        atmosphere.addColorStop(0, "rgba(45,224,194,.07)"); atmosphere.addColorStop(.35, "rgba(140,124,240,.035)"); atmosphere.addColorStop(1, "rgba(10,14,19,0)"); context.fillStyle = atmosphere; context.fillRect(0, 0, width, height);
        drawGrid(context, width, height, horizon, time); drawParticles(context, width, height, time); drawStreams(context, width, height, time);
        const coreX = width * (document.body.classList.contains("public-page") ? .68 : document.body.classList.contains("auth-page") ? .28 : .52); const coreY = height * .48;
        drawNeuralNetwork(context, width, height, time, coreX, coreY); drawCore(context, width, height, time);
    };

    const drawScene = (item, time) => {
        const { context, size, points } = item;
        if (!context) return;
        const { width, height } = size; context.clearRect(0, 0, width, height);
        const cx = width * (.5 + state.mouseX * .025); const cy = height * (.5 + state.mouseY * .025); const scale = Math.min(width, height);
        const positions = points.map((point) => { const angle = point.angle + (reducedMotion ? 0 : time * point.speed); const orbit = scale * point.radius; return { x: cx + Math.cos(angle) * orbit, y: cy + Math.sin(angle) * orbit * .5, z: Math.sin(angle) }; });
        context.lineWidth = 1; positions.forEach((point, index) => positions.slice(index + 1).forEach((other) => { const distance = Math.hypot(point.x - other.x, point.y - other.y); if (distance < scale * .16) { context.strokeStyle = `rgba(45,224,194,${Math.max(0, .18 - distance / scale)})`; context.beginPath(); context.moveTo(point.x, point.y); context.lineTo(other.x, other.y); context.stroke(); } }));
        const glow = context.createRadialGradient(cx, cy, 0, cx, cy, scale * .28); glow.addColorStop(0, "rgba(45,224,194,.18)"); glow.addColorStop(.45, "rgba(140,124,240,.08)"); glow.addColorStop(1, "rgba(0,0,0,0)"); context.fillStyle = glow; context.beginPath(); context.arc(cx, cy, scale * .3, 0, Math.PI * 2); context.fill();
        positions.forEach((point) => { context.fillStyle = point.z > 0 ? "#2DE0C2" : "rgba(140,124,240,.7)"; context.beginPath(); context.arc(point.x, point.y, 1.5 + (point.z + 1) * 1.3, 0, Math.PI * 2); context.fill(); });
        context.save(); context.translate(cx, cy); context.rotate(reducedMotion ? 0 : time * .00035); context.strokeStyle = "rgba(45,224,194,.62)"; context.setLineDash([5, 8]); context.beginPath(); context.ellipse(0, 0, scale * .27, scale * .09, 0, 0, Math.PI * 2); context.stroke(); context.rotate(Math.PI / 3); context.strokeStyle = "rgba(140,124,240,.42)"; context.beginPath(); context.ellipse(0, 0, scale * .24, scale * .075, 0, 0, Math.PI * 2); context.stroke(); context.restore();
        context.strokeStyle = "rgba(237,241,244,.15)"; context.setLineDash([]); context.beginPath(); context.arc(cx, cy, scale * .13, 0, Math.PI * 2); context.stroke();
    };

    let running = true; let frameId = 0; let previousTime = 0;
    const animate = (time) => {
        if (!running) return;
        const delta = Math.min(32, previousTime ? time - previousTime : 16); previousTime = time;
        state.mouseX += (state.targetX - state.mouseX) * Math.min(.12, delta * .006); state.mouseY += (state.targetY - state.mouseY) * Math.min(.12, delta * .006); state.scroll += (state.targetScroll - state.scroll) * Math.min(.08, delta * .004);
        drawWorld(time); scenes.forEach((item) => drawScene(item, time));
        if (cursor) cursor.style.transform = `translate3d(${state.cursorX}px, ${state.cursorY}px, 0)`;
        cards.forEach((card) => { card.x += (card.targetX - card.x) * .12; card.y += (card.targetY - card.y) * .12; card.element.style.setProperty("--tilt-x", `${card.x.toFixed(2)}deg`); card.element.style.setProperty("--tilt-y", `${card.y.toFixed(2)}deg`); });
        frameId = requestAnimationFrame(animate);
    };
    frameId = requestAnimationFrame(animate);
    window.addEventListener("pagehide", () => { running = false; cancelAnimationFrame(frameId); }, { once: true });
    window.addEventListener("pageshow", () => { if (!running) { running = true; previousTime = 0; frameId = requestAnimationFrame(animate); } }, { passive: true });
})();
