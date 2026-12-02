"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { Html } from "@react-three/drei";
import * as THREE from "three";

// ── Layer data ─────────────────────────────────────────────
// Order matches the refracted fan from top to bottom.
const BANDS = [
  { color: "#5eead4", label: "Symbols & Relationships", lines: ["Symbols &", "Relationships"] },
  { color: "#38bdf8", label: "Import & Call Graph", lines: ["Import &", "Call Graph"] },
  { color: "#818cf8", label: "Security Analysis", lines: ["Security Analysis"] },
  { color: "#c084fc", label: "PR Evidence Layer", lines: ["PR Evidence Layer"] },
  { color: "#f472b6", label: "LLM Explanation", lines: ["LLM Explanation"] },
] as const;

const BAND_ENDS: Array<[number, number, number]> = [
  [1.92, 1.04, 0.1],
  [2.02, 0.47, 0.12],
  [2.07, -0.1, 0.14],
  [2.0, -0.67, 0.12],
  [1.9, -1.24, 0.1],
];

const EXIT: [number, number, number] = [0.48, 0.1, 0.07];
const BEND_POINT: [number, number, number] = [0.18, 0.17, 0.06];
const INCOMING_START: [number, number, number] = [-2.34, 0.26, 0.18];
const INCOMING_ENTRY: [number, number, number] = [-0.47, 0.25, 0.09];

const MINT = "#5eead4";
const CYAN = "#38bdf8";

// ── Geometry helpers ──────────────────────────────────────

const PRISM_APEX: [number, number] = [0, 1.02];
const PRISM_LEFT: [number, number] = [-0.98, -0.64];
const PRISM_RIGHT: [number, number] = [0.98, -0.64];
const PRISM_DEPTH = 1.06;

function usePrismGeometry() {
  const geometry = useMemo(() => {
    const shape = new THREE.Shape();
    shape.moveTo(PRISM_APEX[0], PRISM_APEX[1]);
    shape.lineTo(PRISM_LEFT[0], PRISM_LEFT[1]);
    shape.lineTo(PRISM_RIGHT[0], PRISM_RIGHT[1]);
    shape.closePath();

    const g = new THREE.ExtrudeGeometry(shape, {
      depth: PRISM_DEPTH,
      bevelEnabled: false,
      curveSegments: 1,
      steps: 1,
    });
    g.translate(0, 0, -PRISM_DEPTH / 2);
    g.computeVertexNormals();
    return g;
  }, []);

  useEffect(() => () => geometry.dispose(), [geometry]);
  return geometry;
}

function useEdgesGeometry(geometry: THREE.BufferGeometry) {
  const edges = useMemo(() => new THREE.EdgesGeometry(geometry, 1), [geometry]);
  useEffect(() => () => edges.dispose(), [edges]);
  return edges;
}

// ── Shaders ───────────────────────────────────────────────

const GLOW_VERT = /* glsl */ `
  varying vec3 vPos;
  void main() {
    vPos = position;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const GLOW_FRAG = /* glsl */ `
  uniform float uTime;
  uniform vec3 uColorA;
  uniform vec3 uColorB;
  varying vec3 vPos;

  void main() {
    float d = length(vec2(vPos.x * 0.82, (vPos.y - 0.08) * 0.95));
    float core = smoothstep(1.05, 0.0, d);
    float scan = 0.5 + 0.5 * sin(vPos.y * 26.0 - uTime * 1.1);
    float edge = smoothstep(0.92, 0.32, d) * 0.15;
    float alpha = core * (0.12 + 0.04 * scan) + edge;
    vec3 col = mix(uColorA, uColorB, smoothstep(-0.6, 1.0, vPos.y));
    gl_FragColor = vec4(col, alpha);
  }
`;

const SHEEN_FRAG = /* glsl */ `
  uniform float uTime;
  varying vec3 vPos;

  void main() {
    float band = smoothstep(0.26, 0.0, abs(vPos.x * 0.62 + vPos.y - 0.2));
    float fall = smoothstep(1.25, 0.1, length(vec2(vPos.x * 0.78, vPos.y - 0.05)));
    float shimmer = 0.85 + 0.15 * sin(uTime * 0.8);
    gl_FragColor = vec4(0.78, 0.97, 1.0, band * fall * 0.1 * shimmer);
  }
`;

const HALO_VERT = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const HALO_FRAG = /* glsl */ `
  uniform float uTime;
  uniform vec3 uColorA;
  uniform vec3 uColorB;
  varying vec2 vUv;

  void main() {
    vec2 p = vUv - vec2(0.56, 0.5);
    p.x *= 0.82;
    float d = length(p);
    float halo = smoothstep(0.52, 0.0, d);
    float breathe = 0.86 + 0.14 * sin(uTime * 0.6);
    vec3 col = mix(uColorA, uColorB, smoothstep(0.2, 0.9, vUv.y));
    gl_FragColor = vec4(col, halo * halo * 0.26 * breathe);
  }
`;

const FLARE_FRAG = /* glsl */ `
  uniform float uTime;
  varying vec2 vUv;

  void main() {
    float d = length(vUv - 0.5);
    float core = smoothstep(0.13, 0.0, d);
    float glow = smoothstep(0.5, 0.0, d);
    float pulse = 0.88 + 0.12 * sin(uTime * 1.7);
    gl_FragColor = vec4(0.82, 1.0, 0.99, (core * 0.5 + glow * 0.16) * pulse);
  }
`;

// ── Small building blocks ─────────────────────────────────

function Ray({
  start,
  end,
  color,
  radius = 0.02,
  opacity = 0.55,
  phase = 0,
  animate = true,
}: {
  start: [number, number, number];
  end: [number, number, number];
  color: string;
  radius?: number;
  opacity?: number;
  phase?: number;
  animate?: boolean;
}) {
  const glowRef = useRef<THREE.MeshBasicMaterial>(null);

  const { position, quaternion, length } = useMemo(() => {
    const s = new THREE.Vector3(...start);
    const e = new THREE.Vector3(...end);
    const dir = new THREE.Vector3().subVectors(e, s);
    const len = dir.length();
    const mid = new THREE.Vector3().addVectors(s, e).multiplyScalar(0.5);
    const quat = new THREE.Quaternion().setFromUnitVectors(
      new THREE.Vector3(0, 1, 0),
      dir.normalize(),
    );
    return { position: mid, quaternion: quat, length: len };
  }, [start, end]);

  const coreColor = useMemo(
    () => new THREE.Color(color).lerp(new THREE.Color("#ffffff"), 0.55).getStyle(),
    [color],
  );

  useFrame(({ clock }) => {
    if (!animate || !glowRef.current) return;
    const t = clock.elapsedTime;
    glowRef.current.opacity = opacity * (0.16 + 0.07 * Math.sin(t * 1.3 + phase));
  });

  return (
    <group position={position} quaternion={quaternion}>
      <mesh renderOrder={3}>
        <cylinderGeometry args={[radius * 3.4, radius * 3.4, length, 8, 1, true]} />
        <meshBasicMaterial
          color={color}
          transparent
          opacity={opacity * 0.22}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
          side={THREE.DoubleSide}
          toneMapped={false}
        />
      </mesh>
      <mesh renderOrder={4}>
        <cylinderGeometry args={[radius * 1.25, radius * 1.25, length, 8, 1, true]} />
        <meshBasicMaterial
          ref={glowRef}
          color={color}
          transparent
          opacity={opacity * 0.5}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
          side={THREE.DoubleSide}
          toneMapped={false}
        />
      </mesh>
      <mesh renderOrder={5}>
        <cylinderGeometry args={[radius * 0.42, radius * 0.42, length, 6, 1, true]} />
        <meshBasicMaterial
          color={coreColor}
          transparent
          opacity={opacity * 0.62}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
          side={THREE.DoubleSide}
          toneMapped={false}
        />
      </mesh>
    </group>
  );
}

function Photons({
  start,
  end,
  color,
  count = 1,
  speed = 0.22,
  size = 0.016,
  animate = true,
}: {
  start: [number, number, number];
  end: [number, number, number];
  color: string;
  count?: number;
  speed?: number;
  size?: number;
  animate?: boolean;
}) {
  const group = useRef<THREE.Group>(null);
  const endpoints = useMemo(
    () => ({
      a: new THREE.Vector3(...start),
      b: new THREE.Vector3(...end),
    }),
    [start, end],
  );
  const offsets = useMemo(
    () => Array.from({ length: count }, (_, i) => (i + 0.35) / count),
    [count],
  );

  useFrame(({ clock }) => {
    if (!animate || !group.current) return;
    const t = clock.elapsedTime * speed;
    group.current.children.forEach((child, i) => {
      const k = (t + offsets[i]) % 1;
      child.position.lerpVectors(endpoints.a, endpoints.b, k);
      const fade = Math.sin(Math.PI * k);
      child.scale.setScalar(0.6 + fade * 0.8);
    });
  });

  return (
    <group ref={group}>
      {Array.from({ length: count }, (_, i) => (
        <mesh key={i} position={start} renderOrder={6}>
          <sphereGeometry args={[size, 8, 8]} />
          <meshBasicMaterial
            color={color}
            transparent
            opacity={0.85}
            blending={THREE.AdditiveBlending}
            depthWrite={false}
            toneMapped={false}
          />
        </mesh>
      ))}
    </group>
  );
}

function LeaderLine({
  from,
  to,
  color,
}: {
  from: [number, number, number];
  to: [number, number, number];
  color: string;
}) {
  const geometry = useMemo(() => {
    const g = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(...from),
      new THREE.Vector3(...to),
    ]);
    return g;
  }, [from, to]);
  useEffect(() => () => geometry.dispose(), [geometry]);

  return (
    <lineSegments geometry={geometry} renderOrder={7}>
      <lineBasicMaterial
        color={color}
        transparent
        opacity={0.55}
        depthWrite={false}
        toneMapped={false}
      />
    </lineSegments>
  );
}

function EndDot({
  position,
  color,
  animate = true,
}: {
  position: [number, number, number];
  color: string;
  animate?: boolean;
}) {
  const halo = useRef<THREE.Mesh>(null);
  const mat = useRef<THREE.MeshBasicMaterial>(null);

  useFrame(({ clock }) => {
    if (!animate || !halo.current || !mat.current) return;
    const pulse = 1 + Math.sin(clock.elapsedTime * 1.8 + position[1] * 3) * 0.12;
    halo.current.scale.setScalar(pulse);
    mat.current.opacity = 0.14 + Math.sin(clock.elapsedTime * 1.6 + position[0]) * 0.04;
  });

  return (
    <group position={position} renderOrder={8}>
      <mesh ref={halo}>
        <sphereGeometry args={[0.075, 12, 12]} />
        <meshBasicMaterial
          ref={mat}
          color={color}
          transparent
          opacity={0.16}
          blending={THREE.AdditiveBlending}
          depthWrite={false}
          toneMapped={false}
        />
      </mesh>
      <mesh>
        <sphereGeometry args={[0.021, 10, 10]} />
        <meshBasicMaterial color={color} toneMapped={false} />
      </mesh>
    </group>
  );
}

function Flare({
  position,
  animate = true,
}: {
  position: [number, number, number];
  animate?: boolean;
}) {
  const mat = useRef<THREE.ShaderMaterial>(null);
  const uniforms = useMemo(() => ({ uTime: { value: 0 } }), []);

  useFrame(({ clock }) => {
    if (animate && mat.current) mat.current.uniforms.uTime.value = clock.elapsedTime;
  });

  return (
    <mesh position={position} renderOrder={6}>
      <planeGeometry args={[0.95, 0.95]} />
      <shaderMaterial
        ref={mat}
        uniforms={uniforms}
        vertexShader={HALO_VERT}
        fragmentShader={FLARE_FRAG}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
        toneMapped={false}
      />
    </mesh>
  );
}

// ── Prism body ────────────────────────────────────────────
function PrismBody({ animate }: { animate: boolean }) {
  const geometry = usePrismGeometry();
  const edges = useEdgesGeometry(geometry);
  const glowMat = useRef<THREE.ShaderMaterial>(null);
  const sheenMat = useRef<THREE.ShaderMaterial>(null);
  const haloMat = useRef<THREE.ShaderMaterial>(null);

  const glowUniforms = useMemo(
    () => ({
      uTime: { value: 0 },
      uColorA: { value: new THREE.Color(MINT) },
      uColorB: { value: new THREE.Color(CYAN) },
    }),
    [],
  );
  const sheenUniforms = useMemo(() => ({ uTime: { value: 0 } }), []);
  const haloUniforms = useMemo(
    () => ({
      uTime: { value: 0 },
      uColorA: { value: new THREE.Color("#0b2b3a") },
      uColorB: { value: new THREE.Color("#1b4a63") },
    }),
    [],
  );

  useFrame(({ clock }) => {
    if (!animate) return;
    const t = clock.elapsedTime;
    if (glowMat.current) glowMat.current.uniforms.uTime.value = t;
    if (sheenMat.current) sheenMat.current.uniforms.uTime.value = t;
    if (haloMat.current) haloMat.current.uniforms.uTime.value = t * 0.7;
  });

  return (
    <group>
      {/* Backdrop halo */}
      <mesh position={[0.2, 0.05, -1.45]} renderOrder={0}>
        <planeGeometry args={[4.3, 3.6]} />
        <shaderMaterial
          ref={haloMat}
          uniforms={haloUniforms}
          vertexShader={HALO_VERT}
          fragmentShader={HALO_FRAG}
          transparent
          depthWrite={false}
          blending={THREE.AdditiveBlending}
          toneMapped={false}
        />
      </mesh>

      {/* Glass body */}
      <mesh geometry={geometry} renderOrder={2}>
        <meshPhysicalMaterial
          color="#a9ecff"
          transparent
          opacity={0.15}
          roughness={0.06}
          metalness={0}
          clearcoat={1}
          clearcoatRoughness={0.05}
          reflectivity={0.7}
          ior={1.5}
          side={THREE.DoubleSide}
          depthWrite={false}
          toneMapped={false}
        />
      </mesh>

      {/* Inner refraction glow, clipped to the prism silhouette */}
      <mesh geometry={geometry} scale={[0.9, 0.9, 0.55]} renderOrder={1}>
        <shaderMaterial
          ref={glowMat}
          uniforms={glowUniforms}
          vertexShader={GLOW_VERT}
          fragmentShader={GLOW_FRAG}
          transparent
          depthWrite={false}
          blending={THREE.AdditiveBlending}
          side={THREE.DoubleSide}
          toneMapped={false}
        />
      </mesh>

      {/* Diagonal specular sheen across the front face */}
      <mesh geometry={geometry} scale={[0.985, 0.985, 0.98]} renderOrder={2}>
        <shaderMaterial
          ref={sheenMat}
          uniforms={sheenUniforms}
          vertexShader={GLOW_VERT}
          fragmentShader={SHEEN_FRAG}
          transparent
          depthWrite={false}
          blending={THREE.AdditiveBlending}
          side={THREE.DoubleSide}
          toneMapped={false}
        />
      </mesh>

      {/* Crisp mint edges */}
      <lineSegments geometry={edges} renderOrder={9}>
        <lineBasicMaterial
          color="#8ff5e5"
          transparent
          opacity={0.92}
          depthWrite={false}
          toneMapped={false}
        />
      </lineSegments>

      {/* Subtle outer edge echo */}
      <lineSegments geometry={edges} scale={[1.012, 1.012, 1.012]} renderOrder={1}>
        <lineBasicMaterial
          color={MINT}
          transparent
          opacity={0.12}
          depthWrite={false}
          toneMapped={false}
        />
      </lineSegments>
    </group>
  );
}

// ── Orbiting guide rings ──────────────────────────────────

function GuideRings({ animate }: { animate: boolean }) {
  const outer = useRef<THREE.Group>(null);
  const inner = useRef<THREE.Group>(null);

  useFrame(({ clock }) => {
    if (!animate) return;
    const t = clock.elapsedTime;
    if (outer.current) outer.current.rotation.z = t * 0.06;
    if (inner.current) inner.current.rotation.z = -t * 0.045;
  });

  return (
    <group>
      <group ref={outer} rotation={[1.32, 0.08, 0.15]}>
        <mesh renderOrder={1}>
          <torusGeometry args={[1.72, 0.0028, 6, 180]} />
          <meshBasicMaterial
            color={MINT}
            transparent
            opacity={0.11}
            depthWrite={false}
            toneMapped={false}
          />
        </mesh>
      </group>
      <group ref={inner} rotation={[1.38, -0.2, -0.4]}>
        <mesh renderOrder={1}>
          <torusGeometry args={[1.42, 0.0022, 6, 160]} />
          <meshBasicMaterial
            color={CYAN}
            transparent
            opacity={0.09}
            depthWrite={false}
            toneMapped={false}
          />
        </mesh>
      </group>
    </group>
  );
}

// ── Dust field ────────────────────────────────────────────

function Dust() {
  const positions = useMemo(() => {
    const arr = new Float32Array(64 * 3);
    for (let i = 0; i < 64; i++) {
      arr[i * 3] = (Math.random() - 0.5) * 5.6;
      arr[i * 3 + 1] = (Math.random() - 0.5) * 3.6;
      arr[i * 3 + 2] = (Math.random() - 0.5) * 2.4 - 0.3;
    }
    return arr;
  }, []);

  return (
    <points renderOrder={1}>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
      </bufferGeometry>
      <pointsMaterial
        size={0.02}
        color="#9ff5ea"
        transparent
        opacity={0.4}
        sizeAttenuation
        depthWrite={false}
        blending={THREE.AdditiveBlending}
        toneMapped={false}
      />
    </points>
  );
}

// ── Camera fit ────────────────────────────────────────────

function CameraFit() {
  const { camera, size, invalidate } = useThree();

  useEffect(() => {
    const persp = camera as THREE.PerspectiveCamera;
    const aspect = size.width / Math.max(size.height, 1);
    const fov = THREE.MathUtils.degToRad(persp.fov);
    const fitWidth = aspect < 1.1 ? 5.1 : 5.9;
    const fitHeight = 4.55;
    const zW = fitWidth / 2 / (aspect * Math.tan(fov / 2));
    const zH = fitHeight / 2 / Math.tan(fov / 2);
    const z = Math.max(zW, zH);

    persp.position.set(0.06, 0.08, z);
    persp.lookAt(0, 0, 0);
    persp.updateProjectionMatrix();
    invalidate();
  }, [camera, size, invalidate]);

  return null;
}

// ── Labels ────────────────────────────────────────────────

function Label({
  position,
  color,
  lines,
  delay = 0,
  chip = false,
  hideOnMobile = false,
}: {
  position: [number, number, number];
  color: string;
  lines: readonly string[];
  delay?: number;
  chip?: boolean;
  hideOnMobile?: boolean;
}) {
  return (
    <Html
      position={position}
      center={false}
      zIndexRange={[40, 10]}
      style={{ pointerEvents: "none", userSelect: "none" }}
    >
      <div
        style={{
          transform: "translate(0, -50%)",
          animation: `prism-label-in 700ms cubic-bezier(0.16, 1, 0.3, 1) ${delay}ms both`,
        }}
        className={`${hideOnMobile ? "hidden sm:flex" : "flex"} items-center gap-1.5 whitespace-nowrap`}
      >
        {!chip && (
          <>
            <span
              style={{
                width: 3,
                height: 3,
                borderRadius: 999,
                background: color,
                boxShadow: `0 0 6px ${color}`,
              }}
            />
            <span
              style={{
                width: 14,
                height: 1,
                background: color,
                opacity: 0.7,
                boxShadow: `0 0 6px ${color}55`,
              }}
            />
          </>
        )}
        <span
          className="font-mono text-[8.5px] uppercase leading-[1.3] sm:text-[9.5px]"
          style={{
            color,
            letterSpacing: "0.12em",
            textShadow: "0 1px 10px rgba(3, 8, 14, 0.95), 0 0 3px rgba(3, 8, 14, 1)",
            ...(chip
              ? {
                  padding: "2px 6px",
                  borderRadius: 3,
                  background: "rgba(4, 9, 14, 0.72)",
                  border: `1px solid ${color}2b`,
                }
              : null),
          }}
        >
          {lines.map((line) => (
            <span key={line} className="block">
              {line}
            </span>
          ))}
        </span>
      </div>
    </Html>
  );
}

// ── Scene ─────────────────────────────────────────────────

function Scene({ animate }: { animate: boolean }) {
  const rig = useRef<THREE.Group>(null);

  useFrame(({ clock }) => {
    if (!animate || !rig.current) return;
    const t = clock.elapsedTime;
    rig.current.rotation.y = Math.sin(t * 0.24) * 0.15;
    rig.current.rotation.x = Math.sin(t * 0.18 + 1.2) * 0.04 - 0.015;
    rig.current.position.y = Math.sin(t * 0.4) * 0.035;
  });

  return (
    <>
      <ambientLight intensity={0.55} />
      <directionalLight position={[4, 6, 6]} intensity={1.4} color="#d8f2ff" />
      <directionalLight position={[-4, -2, 3]} intensity={0.5} color="#5eead4" />
      <pointLight position={[-3, 1.5, 3.2]} intensity={16} distance={9} color={MINT} />
      <pointLight position={[3, -1.8, 3.6]} intensity={12} distance={10} color={CYAN} />

      <group ref={rig} position={[-0.34, -0.02, 0]} rotation={[0, 0.11, 0]}>
        <Dust />
        <GuideRings animate={animate} />
        <PrismBody animate={animate} />

        {/* Incoming repository-data beam */}
        <Ray
          start={INCOMING_START}
          end={INCOMING_ENTRY}
          color="#c7f2ff"
          radius={0.016}
          opacity={0.62}
          animate={animate}
        />
        <Photons
          start={INCOMING_START}
          end={INCOMING_ENTRY}
          color="#e8fdff"
          count={5}
          speed={0.16}
          animate={animate}
        />
        <Label
          position={[-1.95, 0.55, 0.18]}
          color="#b7e9f2"
          lines={["Repository Data"]}
        />

        {/* Light path inside the glass, bending toward the split point */}
        <Ray
          start={INCOMING_ENTRY}
          end={BEND_POINT}
          color="#d9fbff"
          radius={0.012}
          opacity={0.3}
          animate={animate}
        />
        <Ray
          start={BEND_POINT}
          end={EXIT}
          color="#d9fbff"
          radius={0.011}
          opacity={0.26}
          animate={animate}
        />
        <Flare position={[0.53, 0.1, 0.22]} animate={animate} />

        {/* Refracted intelligence layers */}
        {BANDS.map((band, i) => {
          const end = BAND_ENDS[i];
          const anchor: [number, number, number] = [end[0] + 0.18, end[1], end[2]];
          return (
            <group key={band.label}>
              <Ray
                start={EXIT}
                end={end}
                color={band.color}
                radius={i === 2 ? 0.024 : 0.021}
                opacity={0.52}
                phase={i * 1.1}
                animate={animate}
              />
              <Photons
                start={EXIT}
                end={end}
                color={band.color}
                count={1}
                speed={0.3 + i * 0.03}
                size={0.013}
                animate={animate}
              />
              <LeaderLine from={end} to={anchor} color={band.color} />
              <EndDot position={end} color={band.color} animate={animate} />
              <Label
                position={anchor}
                color={band.color}
                lines={band.lines}
                chip
                hideOnMobile
                delay={180 + i * 90}
              />
            </group>
          );
        })}

        {/* Prism title */}
        <Label
          position={[0, 1.34, 0.5]}
          color="#d7fff8"
          lines={["PRISM"]}
          delay={80}
        />
      </group>

      <CameraFit />
    </>
  );
}

// ── Root ──────────────────────────────────────────────────

export default function PrismModel3D({ className }: { className?: string }) {
  const host = useRef<HTMLDivElement>(null);
  const [active, setActive] = useState(true);
  const [reduced, setReduced] = useState(false);

  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduced(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  useEffect(() => {
    const el = host.current;
    if (!el) return;

    const observer = new IntersectionObserver(
      ([entry]) => setActive(entry.isIntersecting && !document.hidden),
      { threshold: 0.05 },
    );
    observer.observe(el);

    const onVisibility = () => setActive(!document.hidden);
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  const animate = !reduced;

  return (
    <div
      ref={host}
      className={className}
      style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}
    >
      <Canvas
        flat
        dpr={[1, 2]}
        frameloop={reduced ? "demand" : active ? "always" : "never"}
        gl={{
          antialias: true,
          alpha: true,
          powerPreference: "high-performance",
          stencil: false,
        }}
        camera={{ position: [0.06, 0.08, 7], fov: 40, near: 0.1, far: 40 }}
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}
      >
        <Scene animate={animate} />
      </Canvas>

      <div className="pointer-events-none absolute inset-x-0 bottom-[4%] flex flex-wrap justify-center gap-x-3.5 gap-y-1.5 px-5 sm:hidden">
        {BANDS.map((band) => (
          <span
            key={band.label}
            className="flex items-center gap-1.5 font-mono text-[8px] uppercase tracking-[0.12em]"
            style={{ color: band.color }}
          >
            <span
              style={{
                width: 4,
                height: 4,
                borderRadius: 999,
                background: band.color,
                boxShadow: `0 0 6px ${band.color}`,
              }}
            />
            {band.label}
          </span>
        ))}
      </div>

      <div className="pointer-events-none absolute bottom-[7%] left-[7%] hidden font-mono text-[8px] uppercase tracking-[0.26em] text-white/20 sm:block">
        Fig. 01 — Signal Refraction
      </div>
    </div>
  );
}
