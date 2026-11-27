import type { Metadata } from 'next'
import './globals.css'
import NavBar from '@/components/NavBar'
import OnboardingWizard from '@/components/OnboardingWizard'
import TerminalWorkspaceProvider from '@/components/TerminalWorkspaceProvider'

export const metadata: Metadata = {
  title: 'Homma Research — Momentum Terminal',
  description: 'Solo small-cap momentum & gap trading command terminal',
}

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="font-mono bg-black text-[var(--foreground)] min-h-screen antialiased">
        <TerminalWorkspaceProvider>
          <NavBar />
          <main className="max-w-[1920px] mx-auto px-3 py-4">{children}</main>
          <OnboardingWizard />
        </TerminalWorkspaceProvider>
      </body>
    </html>
  )
}
