interface GpuNodeSpec {
  id: string;
  x: number;
  y: number;
  side: 'left' | 'right';
  fanDurationA: string;
  fanDurationB: string;
  fanReverse?: boolean;
  packetDelay: string;
  packetDuration: string;
  tracePath: string;
}

const GPU_NODES: GpuNodeSpec[] = [
  {
    id: 'gpu-nw',
    x: 155,
    y: 148,
    side: 'left',
    fanDurationA: '12.5s',
    fanDurationB: '14.5s',
    packetDelay: '0s',
    packetDuration: '4.6s',
    tracePath: 'M 555 260 L 676 260 L 748 332 L 812 396',
  },
  {
    id: 'gpu-ne',
    x: 1365,
    y: 148,
    side: 'right',
    fanDurationA: '14s',
    fanDurationB: '12s',
    fanReverse: true,
    packetDelay: '-1.2s',
    packetDuration: '4.8s',
    tracePath: 'M 1365 260 L 1244 260 L 1172 332 L 1108 396',
  },
  {
    id: 'gpu-sw',
    x: 155,
    y: 708,
    side: 'left',
    fanDurationA: '15.5s',
    fanDurationB: '13.5s',
    fanReverse: true,
    packetDelay: '-2.3s',
    packetDuration: '5.1s',
    tracePath: 'M 555 820 L 676 820 L 748 748 L 812 684',
  },
  {
    id: 'gpu-se',
    x: 1365,
    y: 708,
    side: 'right',
    fanDurationA: '13s',
    fanDurationB: '16s',
    packetDelay: '-3.1s',
    packetDuration: '4.4s',
    tracePath: 'M 1365 820 L 1244 820 L 1172 748 L 1108 684',
  },
];

const FAN_BLADE_ANGLES = Array.from({ length: 7 }, (_, i) => (i * 360) / 7);
const HEATSINK_FINS = Array.from({ length: 48 }, (_, i) => 18 + i * 7.75);
const PCIE_MAIN_PINS = Array.from({ length: 16 }, (_, i) => i);
const PCIE_AUX_PINS = Array.from({ length: 4 }, (_, i) => i);

const X_BRIDGE_FILL_PATH =
  'M 136 24 L 264 24 C 228 62, 224 88, 224 112 C 224 136, 228 162, 264 200 L 136 200 C 172 162, 176 136, 176 112 C 176 88, 172 62, 136 24 Z';
const X_BRIDGE_LEFT_EDGE = 'M 138 25 C 173 62, 178 88, 178 112 C 178 136, 173 162, 138 199';
const X_BRIDGE_RIGHT_EDGE = 'M 262 25 C 227 62, 222 88, 222 112 C 222 136, 227 162, 262 199';
const X_BRIDGE_LEFT_ACCENT = 'M 150 32 C 179 65, 184 89, 184 112 C 184 135, 179 159, 150 192';
const X_BRIDGE_RIGHT_ACCENT = 'M 250 32 C 221 65, 216 89, 216 112 C 216 135, 221 159, 250 192';

function FanRotor({
  cx,
  cy,
  duration,
  reverse,
}: {
  cx: number;
  cy: number;
  duration: string;
  reverse?: boolean;
}) {
  return (
    <g>
      <circle cx={cx} cy={cy} r={47} className="gpu-fan-bezel" />
      <circle cx={cx} cy={cy} r={42} className="gpu-fan-stator" />
      <circle cx={cx} cy={cy} r={36} className="gpu-fan-well" />
      <g
        className={`gpu-fan-rotor${reverse ? ' is-reverse' : ''}`}
        style={{ animationDuration: duration }}
      >
        <circle cx={cx} cy={cy} r={35} fill="none" />
        {FAN_BLADE_ANGLES.map((angle) => (
          <path
            key={angle}
            d={`M ${cx - 2.5} ${cy - 8.5} C ${cx + 9} ${cy - 14}, ${cx + 15} ${cy - 24}, ${cx + 7} ${cy - 33.5} C ${cx + 1} ${cy - 33}, ${cx - 4.5} ${cy - 24}, ${cx - 5.5} ${cy - 8.5} Z`}
            transform={`rotate(${angle.toFixed(2)} ${cx} ${cy})`}
            className="gpu-fan-blade"
          />
        ))}
        <circle cx={cx} cy={cy} r={8.5} className="gpu-fan-hub" />
        <circle cx={cx} cy={cy} r={5} className="gpu-fan-hub-ring" />
        <circle cx={cx} cy={cy} r={2} className="gpu-fan-hub-dot" />
      </g>
    </g>
  );
}

function GpuShroudVector({ node }: { node: GpuNodeSpec }) {
  const isRight = node.side === 'right';
  const bracketX = isRight ? 398 : -7;
  const pcieStart = isRight ? 158 : 74;
  const clipId = `${node.id}-shroud-clip`;

  return (
    <g transform={`translate(${node.x} ${node.y})`} className="gpu-node-group">
      <defs>
        <clipPath id={clipId}>
          <rect x={8} y={32} width={384} height={160} rx={13} />
        </clipPath>
      </defs>

      {/* Minimal outer I/O mounting lip */}
      <rect x={bracketX} y={40} width={9} height={144} rx={4} className="gpu-bracket" />
      <circle cx={bracketX + 4.5} cy={54} r={1.8} className="gpu-bracket-hole" />
      <circle cx={bracketX + 4.5} cy={170} r={1.8} className="gpu-bracket-hole" />

      {/* Outer metallic shroud with double hairline bevel */}
      <rect x={0} y={24} width={400} height={176} rx={20} className="gpu-shroud-outer" />
      <rect x={6} y={30} width={388} height={164} rx={15} className="gpu-shroud-inner" />
      <line x1={26} y1={25} x2={374} y2={25} className="gpu-shroud-specular" />

      {/* Ultra-thin vertical heatsink fin array inside open vents */}
      <g clipPath={`url(#${clipId})`} className="gpu-heatsink-bank">
        {HEATSINK_FINS.map((fx) => (
          <line key={fx} x1={fx} y1={32} x2={fx} y2={192} className="gpu-heatsink-fin" />
        ))}
        <line x1={8} y1={112} x2={392} y2={112} className="gpu-heatsink-rail" />
      </g>

      {/* Shroud vent perimeter framing & precision chamfer arcs */}
      <rect x={14} y={38} width={372} height={148} rx={12} className="gpu-vent-frame" />

      {/* Founders-Edition hourglass / X-frame center bridge */}
      <path d={X_BRIDGE_FILL_PATH} className="gpu-xbridge-body" />
      <path d={X_BRIDGE_LEFT_EDGE} className="gpu-xbridge-chrome" />
      <path d={X_BRIDGE_RIGHT_EDGE} className="gpu-xbridge-chrome" />
      <path d={X_BRIDGE_LEFT_ACCENT} className="gpu-xbridge-glow" />
      <path d={X_BRIDGE_RIGHT_ACCENT} className="gpu-xbridge-glow" />
      <path d={X_BRIDGE_LEFT_ACCENT} className="gpu-xbridge-accent" />
      <path d={X_BRIDGE_RIGHT_ACCENT} className="gpu-xbridge-accent" />
      <line x1={188} y1={112} x2={212} y2={112} className="gpu-xbridge-seam" />
      <circle cx={200} cy={112} r={2.2} className="gpu-xbridge-core" />

      {/* Precision dual cooling fan wells (r=36) */}
      <FanRotor
        cx={96}
        cy={112}
        duration={node.fanDurationA}
        reverse={node.fanReverse}
      />
      <FanRotor
        cx={304}
        cy={112}
        duration={node.fanDurationB}
        reverse={!node.fanReverse}
      />

      {/* Subtle corner fastener dots */}
      <circle cx={22} cy={46} r={1.5} className="gpu-fastener" />
      <circle cx={378} cy={46} r={1.5} className="gpu-fastener" />
      <circle cx={22} cy={178} r={1.5} className="gpu-fastener" />
      <circle cx={378} cy={178} r={1.5} className="gpu-fastener" />

      {/* Bottom PCIe edge connector strip */}
      <g className="gpu-pcie-connector">
        <rect x={pcieStart} y={200} width={32} height={8} rx={1.5} className="gpu-pcie-tab" />
        <rect x={pcieStart + 38} y={200} width={130} height={8} rx={1.5} className="gpu-pcie-tab" />
        {PCIE_AUX_PINS.map((pin) => (
          <line
            key={`aux-${pin}`}
            x1={pcieStart + 6 + pin * 6.5}
            y1={201.5}
            x2={pcieStart + 6 + pin * 6.5}
            y2={206.5}
            className="gpu-pcie-pin"
          />
        ))}
        {PCIE_MAIN_PINS.map((pin) => (
          <line
            key={`main-${pin}`}
            x1={pcieStart + 45 + pin * 7.6}
            y1={201.5}
            x2={pcieStart + 45 + pin * 7.6}
            y2={206.5}
            className="gpu-pcie-pin"
          />
        ))}
      </g>
    </g>
  );
}

/**
 * Pure geometric, text-free vector backdrop of 4 Founders-Edition-inspired GPU
 * shrouds connected by PCB traces to a central orchestration ring.
 */
export function RunningGpusBackdrop() {
  return (
    <div className="auth-gpu-backdrop" aria-hidden="true">
      <svg
        className="auth-gpu-svg"
        viewBox="0 0 1920 1080"
        preserveAspectRatio="xMidYMid slice"
        role="presentation"
      >
        <defs>
          <radialGradient id="auth-ring-glow" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#8BE9FD" stopOpacity="0.16" />
            <stop offset="52%" stopColor="#BD93F9" stopOpacity="0.08" />
            <stop offset="100%" stopColor="#1E1F29" stopOpacity="0" />
          </radialGradient>
        </defs>

        {/* Schematic guide crosshairs */}
        <line x1={960} y1={0} x2={960} y2={1080} className="gpu-axis-line" />
        <line x1={0} y1={540} x2={1920} y2={540} className="gpu-axis-line" />
        <line x1={120} y1={48} x2={1800} y2={48} className="gpu-frame-rail" />
        <line x1={120} y1={1032} x2={1800} y2={1032} className="gpu-frame-rail" />

        {/* Central AllReduce orchestration ring */}
        <circle cx={960} cy={540} r={445} fill="url(#auth-ring-glow)" />
        <circle cx={960} cy={540} r={340} className="gpu-ring-static" />
        <circle cx={960} cy={540} r={390} className="gpu-ring-dashed" />
        <circle cx={960} cy={540} r={436} className="gpu-ring-outer" />

        {/* PCB circuit traces and animated gradient packets */}
        {GPU_NODES.map((node) => (
          <g key={`trace-${node.id}`}>
            <path d={node.tracePath} className="gpu-trace-base" />
            <path
              d={node.tracePath}
              className="gpu-trace-packet"
              style={{
                animationDuration: node.packetDuration,
                animationDelay: node.packetDelay,
              }}
            />
          </g>
        ))}

        {/* Ring terminal & elbow solder pads */}
        <circle cx={676} cy={260} r={3.5} className="gpu-trace-pad" />
        <circle cx={1244} cy={260} r={3.5} className="gpu-trace-pad" />
        <circle cx={676} cy={820} r={3.5} className="gpu-trace-pad" />
        <circle cx={1244} cy={820} r={3.5} className="gpu-trace-pad" />
        <circle cx={812} cy={396} r={5} className="gpu-trace-pad" />
        <circle cx={1108} cy={396} r={5} className="gpu-trace-pad" />
        <circle cx={812} cy={684} r={5} className="gpu-trace-pad" />
        <circle cx={1108} cy={684} r={5} className="gpu-trace-pad" />

        {/* 4 sleek text-free GPU vector shrouds */}
        {GPU_NODES.map((node) => (
          <GpuShroudVector key={node.id} node={node} />
        ))}
      </svg>

      {/* Soft radial obsidian vignette behind .auth-plate */}
      <div className="auth-gpu-vignette" />
    </div>
  );
}
