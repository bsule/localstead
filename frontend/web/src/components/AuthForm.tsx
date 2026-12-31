import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  ClientOnly,
  Link,
  useNavigate,
  useRouter,
} from '@tanstack/react-router'
import { signIn, signUp } from '@/lib/commerce'

import { RobotCheck } from '@/components/RobotCheck'

export function AuthForm({
  signup,
  destination,
}: {
  signup?: boolean
  destination?: string
}) {
  const router = useRouter()
  const navigate = useNavigate()
  const client = useQueryClient()
  const [challengeRequired, setChallengeRequired] = useState(false)
  const [challengeReady, setChallengeReady] = useState(false)
  const challengeActive =
    Boolean(import.meta.env.VITE_TURNSTILE_SITE_KEY) &&
    (signup || challengeRequired)
  const [challengeAttempt, setChallengeAttempt] = useState(0)
  const mutation = useMutation({
    mutationFn: (data: FormData) => {
      const value = (field: string) => String(data.get(field) ?? '')
      const credentials = {
        username: value('username'),
        password: value('password'),
        challenge_token: value('cf-turnstile-response') || undefined,
      }
      return signup
        ? signUp({
            data: {
              ...credentials,
              email: value('email'),
              password2: value('password2'),
              first_name: value('first_name'),
              last_name: value('last_name'),
            },
          })
        : signIn({ data: credentials })
    },
    onSettled: () => {
      if (challengeActive) {
        setChallengeReady(false)
        setChallengeAttempt((attempt) => attempt + 1)
      }
    },
    onSuccess: async (result) => {
      if (!result.user) {
        if ('challengeRequired' in result && result.challengeRequired) {
          setChallengeRequired(true)
        }
        return
      }
      await client.resetQueries({ queryKey: ['cart'] })
      await router.invalidate()
      if (destination) await navigate({ href: destination })
      else await navigate({ to: '/account' })
    },
  })
  return (
    <main className="content collection">
      <section>
        <h1>{signup ? 'Create your account' : 'Sign in'}</h1>
        <ClientOnly>
          <form
            className="stack-form"
            onSubmit={(event) => {
              event.preventDefault()
              mutation.mutate(new FormData(event.currentTarget))
            }}
          >
            <label>
              Username
              <input
                required
                name="username"
                autoComplete="username"
                maxLength={150}
              />
            </label>
            {signup && (
              <>
                <label>
                  Email
                  <input
                    required
                    type="email"
                    name="email"
                    autoComplete="email"
                  />
                </label>
                <label>
                  First name
                  <input name="first_name" autoComplete="given-name" />
                </label>
                <label>
                  Last name
                  <input name="last_name" autoComplete="family-name" />
                </label>
              </>
            )}
            <label>
              Password
              <input
                required
                type="password"
                name="password"
                autoComplete={signup ? 'new-password' : 'current-password'}
              />
            </label>
            {signup && (
              <label>
                Confirm password
                <input
                  required
                  type="password"
                  name="password2"
                  autoComplete="new-password"
                />
              </label>
            )}
            {(mutation.data?.error || mutation.error) && (
              <p role="alert">
                {mutation.data?.error ?? 'Please check the form and try again.'}
              </p>
            )}
            {(signup || challengeRequired) && (
              <RobotCheck
                attempt={challengeAttempt}
                action={signup ? 'signup' : 'login'}
                onReadyChange={setChallengeReady}
              />
            )}
            <button
              type="submit"
              className="button"
              disabled={
                mutation.isPending || (challengeActive && !challengeReady)
              }
            >
              {signup ? 'Create account' : 'Sign in'}
            </button>
            {signup ? (
              <Link to="/login" search={{ redirect: destination }}>
                Already have an account? Sign in
              </Link>
            ) : (
              <Link to="/signup" search={{ redirect: destination }}>
                Create an account
              </Link>
            )}
          </form>
        </ClientOnly>
      </section>
    </main>
  )
}
