import { useEffect, useRef, useState } from 'react'

type Turnstile = {
  render: (
    element: HTMLElement,
    options: Record<string, string | (() => void)>,
  ) => string
  remove: (id: string) => void
}

let scriptLoad: Promise<Turnstile> | undefined

function loadTurnstile() {
  scriptLoad ??= new Promise<Turnstile>((resolve, reject) => {
    const script = document.createElement('script')
    script.src =
      'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit'
    script.async = true
    const fail = () => {
      window.clearTimeout(timeout)
      script.remove()
      reject(new Error('Robot check unavailable'))
    }
    const timeout = window.setTimeout(fail, 10_000)
    script.onload = () => {
      window.clearTimeout(timeout)
      const api = (window as Window & { turnstile?: Turnstile }).turnstile
      if (api) resolve(api)
      else fail()
    }
    script.onerror = fail
    document.head.append(script)
  }).catch((error: unknown) => {
    scriptLoad = undefined
    throw error
  })
  return scriptLoad
}

export function RobotCheck({
  attempt,
  action,
  onReadyChange,
}: {
  attempt: number
  action: 'signup' | 'login'
  onReadyChange: (ready: boolean) => void
}) {
  const key = import.meta.env.VITE_TURNSTILE_SITE_KEY as string | undefined
  const container = useRef<HTMLDivElement>(null)
  const [retry, setRetry] = useState(0)
  const [failedAttempt, setFailedAttempt] = useState('')
  const currentAttempt = `${attempt}-${retry}`

  useEffect(() => {
    if (!key) return
    let dispose: (() => void) | undefined
    let active = true
    const fail = () => {
      if (active) {
        onReadyChange(false)
        setFailedAttempt(currentAttempt)
      }
    }
    void loadTurnstile()
      .then((api) => {
        if (!active || !container.current) return
        const id = api.render(container.current, {
          sitekey: key,
          action,
          theme: 'auto',
          size: window.matchMedia('(max-width: 420px)').matches
            ? 'compact'
            : 'flexible',
          callback: () => {
            if (active) onReadyChange(true)
          },
          'expired-callback': () => {
            if (active) onReadyChange(false)
          },
          'error-callback': fail,
        })
        dispose = () => api.remove(id)
      })
      .catch(fail)
    return () => {
      active = false
      dispose?.()
    }
  }, [key, currentAttempt, action, onReadyChange])

  if (!key) return null
  return (
    <div>
      <div ref={container} />
      {failedAttempt === currentAttempt && (
        <div role="alert">
          The robot check could not load.{' '}
          <button type="button" onClick={() => setRetry(retry + 1)}>
            Retry robot check
          </button>
        </div>
      )}
    </div>
  )
}
