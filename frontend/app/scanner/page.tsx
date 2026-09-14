'use client'

import React from 'react'
import { MTFScannerWidget } from '@/components/MTFScannerWidget'
import { Flame, Shield, Layers, ArrowLeft } from 'lucide-react'
import Link from 'next/link'

export default function ScannerPage() {
  return (
    <div className="space-y-3 max-w-[1920px] mx-auto p-2 sm:p-4 font-mono">
      {/* Page Header */}
      <div className="flex items-center justify-between px-3 py-2.5 bg-[#050505] border border-[#262626]">
        <div className="flex items-center gap-3">
          <Link
            href="/"
            className="p-1 border border-[#262626] bg-black text-gray-400 hover:text-white transition-colors"
            title="Back to Dashboard"
          >
            <ArrowLeft size={13} />
          </Link>
          <div>
            <h1 className="text-sm font-bold text-white uppercase tracking-wider flex items-center gap-2">
              <Flame className="text-[#00ff00]" size={15} />
              Multi-Timeframe S/R Momentum Scanner
            </h1>
            <p className="text-[10px] text-gray-500 mt-0.5">
              Stateless Multi-Timeframe Level Matrix with 100-Point Confluence Scoring & Real-Time Tick Streaming
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 text-xs">
          <Link
            href="/daily-charts"
            className="px-2.5 py-1 border border-[#262626] bg-black text-gray-400 hover:text-white text-[11px] transition-colors"
          >
            Charts
          </Link>
          <Link
            href="/alerts"
            className="px-2.5 py-1 border border-[#262626] bg-black text-gray-400 hover:text-white text-[11px] transition-colors"
          >
            Alert Journal
          </Link>
        </div>
      </div>

      {/* Main MTF Scanner Level Matrix Component */}
      <MTFScannerWidget />
    </div>
  )
}
