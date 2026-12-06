'use client';

import Prism from '@/components/Prism';

interface PageBackgroundProps {
  children: React.ReactNode;
}

export default function PageBackground({ children }: PageBackgroundProps) {
  return (
    <div className="relative min-h-screen bg-white">
      {/* Prism Background Effect */}
      <div 
        className="fixed inset-0 pointer-events-none opacity-30"
        style={{ zIndex: 0 }}
      >
        <Prism
          animationType="rotate"
          timeScale={0.3}
          height={4}
          baseWidth={6}
          scale={4}
          hueShift={0}
          colorFrequency={0.8}
          glow={0.6}
          interactive={false}
        />
      </div>
      
      {/* Content with higher z-index */}
      <div className="relative z-10">
        {children}
      </div>
    </div>
  );
}