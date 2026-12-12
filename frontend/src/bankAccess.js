import { api, asList, query } from './api'

export const hasBankRole = (user) => Boolean(user?.roles?.includes('BLOOD_BANK_STAFF'))

async function findOwnedBank(user) {
  let page = 1

  while (page <= 100) {
    const response = await query('blood-banks/', { verified: 'false', ordering: '-created_at', page })
    const ownedBank = asList(response).find((bank) => bank.verification_status !== 'DIRECTORY_IMPORTED')
    if (ownedBank) return api(`blood-banks/${ownedBank.slug}/`)
    if (!response?.next) break
    page += 1
  }

  page = 1
  while (page <= 100) {
    const response = await query('blood-banks/', { verified: 'true', ordering: '-created_at', page })
    const details = await Promise.all(asList(response).map((bank) => api(`blood-banks/${bank.slug}/`)))
    const ownedBank = details.find((bank) => bank.owner_email === user.email)
    if (ownedBank) return ownedBank
    if (!response?.next) break
    page += 1
  }

  return null
}

export async function getBankAccess(user) {
  if (!hasBankRole(user)) return { allowed: false, reason: 'role' }

  const dashboard = await api('dashboard/me/')
  const bloodBank = await findOwnedBank(user)
  if (!bloodBank) return { allowed: false, reason: 'ownership', dashboard }
  if (!bloodBank.is_active) return { allowed: false, reason: 'inactive', dashboard, bloodBank }
  if (bloodBank.verification_status !== 'VERIFIED') {
    return {
      allowed: false,
      reason: bloodBank.verification_status.toLowerCase(),
      dashboard,
      bloodBank,
    }
  }

  return { allowed: true, dashboard, bloodBank }
}
