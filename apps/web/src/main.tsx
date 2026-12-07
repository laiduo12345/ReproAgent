import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

type Connection = 'checking' | 'connected' | 'unavailable'

const messages: Record<Connection, string> = {
  checking: '正在检查 API 连接',
  connected: 'API 已连接',
  unavailable: '无法连接 API。请确认后端已启动，然后刷新页面。',
}

function App() {
  const [connection, setConnection] = useState<Connection>('checking')

  useEffect(() => {
    const controller = new AbortController()

    async function checkConnection() {
      try {
        const response = await fetch('/api/health', { signal: controller.signal })
        if (!response.ok || (await response.json()).status !== 'ok') {
          setConnection('unavailable')
          return
        }
        setConnection('connected')
      } catch {
        if (!controller.signal.aborted) setConnection('unavailable')
      }
    }

    void checkConnection()
    return () => controller.abort()
  }, [])

  return (
    <main>
      <h1>ReproAgent</h1>
      <p role="status">{messages[connection]}</p>
    </main>
  )
}

createRoot(document.getElementById('root')!).render(<App />)
