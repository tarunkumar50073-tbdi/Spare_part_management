import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import './index.css'
import App from './App.jsx'
import { installTopScrollbars } from './utils/topScrollbars.js'
import { installStickyHeads } from './utils/stickyHeads.js'
import { installChunkReload } from './utils/chunkReload.js'

// A sideways scrollbar above every wide table too (21 Nov 2026).
installTopScrollbars()
// Table headings in view while the page scrolls, in side-scrolling boxes too (1 Dec 2026).
installStickyHeads()
// Old tab after a server update: reload once for the new screen files (3 Dec 2026).
installChunkReload()

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
)
