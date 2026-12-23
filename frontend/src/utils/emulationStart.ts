/** What an emulation start answer means for the user. */
export type EmulationStartNotice = {
  level: 'success' | 'warning' | 'error'
  message: string
}

/** Options for react-hot-toast: a warning has to stay long enough to be read. */
export const WARNING_TOAST = { icon: '!', duration: 15000 }

/**
 * A start is tolerant: it succeeds even when a device, a link or the wireless channel is
 * missing. The backend lists the differences in `warnings`; they must not look like success.
 */
export function emulationStartNotice(
  answer: { success?: boolean; message?: string; warnings?: string[] } | null | undefined,
  successText = 'Emulation started successfully!'
): EmulationStartNotice {
  if (answer?.success === false) {
    return { level: 'error', message: answer.message || 'Failed to start emulation.' }
  }
  const warnings = answer?.warnings ?? []
  if (warnings.length > 0) {
    return {
      level: 'warning',
      message: answer?.message || `Emulation started with warnings: ${warnings.join('; ')}`,
    }
  }
  return { level: 'success', message: successText }
}

type Toaster = {
  (message: string, options?: { icon?: string; duration?: number }): unknown
  success: (message: string) => unknown
  error: (message: string) => unknown
}

/** Shows one toast for a start answer; without `successText` a clean start stays silent. */
export function showStartNotice(
  toast: Toaster,
  answer: Parameters<typeof emulationStartNotice>[0],
  successText?: string
): void {
  const notice = emulationStartNotice(answer, successText)
  if (notice.level === 'error') toast.error(notice.message)
  else if (notice.level === 'warning') toast(notice.message, WARNING_TOAST)
  else if (successText) toast.success(notice.message)
}
