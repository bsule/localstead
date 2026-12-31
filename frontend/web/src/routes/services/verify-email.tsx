import { useMutation } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { createServerFn } from '@tanstack/react-start'
import { z } from 'zod'
import { AuthShell } from '@/components/MarketplaceAuth'
import { errorMessage } from '@/lib/api/errors'
import { sessionClient } from '@/server/session.server'

const verifyEmail = createServerFn({ method: 'POST' })
  .validator(z.string().max(1024).optional())
  .handler(async ({ data: token }) => {
    const api = await sessionClient()
    const result = token
      ? await api.POST('/api/users/verify-email/confirm/', { body: { token } })
      : await api.POST('/api/users/verify-email/')
    if (result.response.ok) {
      const status = result.data?.status
      if (status === 'cooldown')
        return {
          ok: false as const,
          error:
            'We sent a link less than a minute ago. Check your inbox, or wait a minute and try again.',
        }
      return {
        ok: true as const,
        message:
          status === 'sent'
            ? 'Check your inbox for a verification link.'
            : status === 'already_verified'
              ? 'Your email is already verified.'
              : 'Your email is verified.',
      }
    }
    return {
      ok: false as const,
      error: errorMessage(
        result.error,
        'Sign in to request a verification link.',
      ),
    }
  })

export const Route = createFileRoute('/services/verify-email')({
  validateSearch: z.object({
    token: z.string().max(1024).optional().catch(undefined),
  }),
  head: () => ({
    meta: [
      { title: 'Verify your email | Localstead' },
      { name: 'referrer', content: 'no-referrer' },
    ],
  }),
  component: VerifyEmail,
})

function VerifyEmail() {
  const { token } = Route.useSearch()
  const mutation = useMutation({
    mutationFn: (value: string | undefined) => verifyEmail({ data: value }),
  })

  return (
    <AuthShell
      title="Verify your email"
      intro="Confirm that you can receive email at your account address."
    >
      {mutation.data?.ok ? (
        <p role="status">
          {mutation.data.message} <Link to="/services">Browse services</Link>
        </p>
      ) : (
        <>
          {(mutation.data?.error || mutation.isError) && (
            <p role="alert">{mutation.data?.error ?? 'Please try again.'}</p>
          )}
          <button
            className="market-button"
            type="button"
            disabled={mutation.isPending}
            onClick={() => mutation.mutate(token)}
          >
            {token ? 'Confirm email' : 'Send verification link'}
          </button>
          {token && mutation.data?.error && (
            <Link to="/services/verify-email">Request another link</Link>
          )}
        </>
      )}
    </AuthShell>
  )
}
