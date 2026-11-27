import { describe, it, expect } from 'vitest'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import fs from 'node:fs'
import path from 'node:path'
import HeatMap from './HeatMap'

describe('HeatMap (Tailwind Grid / SVG without Plotly)', () => {
  it('contains zero react-plotly.js references in HeatMap.tsx and package.json', () => {
    const src = fs.readFileSync(path.resolve(__dirname, 'HeatMap.tsx'), 'utf8')
    const pkg = fs.readFileSync(path.resolve(__dirname, '..', 'package.json'), 'utf8')
    expect(src).not.toContain('react-plotly')
    expect(src).not.toContain('plotly')
    expect(pkg).not.toContain('react-plotly')
  })

  it('renders Float x RVOL heatmap grid with avg gap values and sample counts', () => {
    const spec = {
      data: [
        {
          type: 'heatmap',
          x: ['<5M', '5–10M'],
          y: ['10x+', '5–10x'],
          z: [
            [42.5, 18.2],
            [null, 12.0],
          ],
          text: [
            [
              '<b>Float:</b> <5M<br><b>RVOL:</b> 10x+<br><b>Avg Gap:</b> +42.5%<br><b>Samples:</b> 14',
              '<b>Float:</b> 5–10M<br><b>RVOL:</b> 10x+<br><b>Avg Gap:</b> +18.2%<br><b>Samples:</b> 6',
            ],
            [
              'Float: <5M<br>RVOL: 5–10x<br>No data',
              '<b>Float:</b> 5–10M<br><b>RVOL:</b> 5–10x<br><b>Avg Gap:</b> +12.0%<br><b>Samples:</b> 3',
            ],
          ],
        },
      ],
      layout: {},
    }

    const html = renderToStaticMarkup(React.createElement(HeatMap, { spec }))
    expect(html).toContain('data-testid="heatmap-grid"')
    expect(html).toContain('+42.5%')
    expect(html).toContain('n=14')
    expect(html).toContain('&lt;5M')
    expect(html).toContain('10x+')
    expect(html).toContain('homma-emerald-scale')
  })

  it('renders empty state cleanly when spec has no values', () => {
    const html = renderToStaticMarkup(
      React.createElement(HeatMap, { spec: { data: [{ type: 'heatmap', z: [], x: [], y: [] }] } })
    )
    expect(html).toContain('No data for this period yet.')
  })
})
