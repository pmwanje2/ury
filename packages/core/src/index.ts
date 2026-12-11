export { createFrappeClient, call, db, auth } from './frappe/client';
export { getLoggedUser, readLoggedUser, isLinkDown, getUserRoles, logout, login } from './frappe/auth';
export type { LogoutOptions } from './frappe/auth';
export { centralLoginPolicy } from './login-policy';
export { loginReturnTarget } from './login-return';
export { PLATFORM_LOGOUT_PATH, POS_LOGOUT_SEAM_PATH, platformLogoutUrl, navigateToLogoutSeam } from './logout-seam';
export { AI_SETTINGS_READER_ROLES, canReadAiSettings, isUserRestrictedFromTableOrders, shouldMaskAmounts, canCaptainTransfer, derivePOSCapabilities } from './frappe/roles';
export { parseFrappeError, parseFrappeServerMessages } from './frappe/errors';
export { watchIdle } from './idle';
export {
  buildDeskUrl,
  withReturnContext,
  getCurrentReturnContext,
  isReturnPathAllowed,
  appLabelForPath,
  DESK_RETURN_PARAM,
  DESK_RETURN_LABEL_PARAM,
  DESK_RETURN_STORAGE_KEY,
  RETURN_TO_ALLOWED_PREFIXES,
} from './frappe/deskLink';
export type { ReturnContext, BuildDeskUrlOptions } from './frappe/deskLink';
export type { POSCapabilities } from './frappe/roles';
export type { User, PosProfileCombined } from './types';
export { isPrintStatusDisabled } from './types';
export {
  storage,
  purgeOfflineSession,
  tellOfflineWorker,
  clearStoredOutletProfile, getOutletCacheGeneration, clearAppStorage, ownedSessionKey, getSessionUser, sessionStorageKey, getUserSessionStorageKey,
  isUryPosRegistration,
  URY_POS_SCOPE,
  URY_POS_CACHE_PREFIX,
} from './storage';
export { gatewayStatusOf, isGatewayUnreachableStatus } from './gateway-status';
export {
  formatCurrency,
  formatCompactCurrency,
  formatFixedAmount,
  siteCurrencyCode,
  currencyDisplaySymbol,
  SAR_SIGN,
  formatInvoiceTime,
  normalizeFrappeTime,
  setActiveCurrency,
  getActiveCurrency,
  currencyFractionDigits,
  MIXED_CURRENCY,
} from './format';
export type { CurrencyInfo } from './format';
export {
  ESC_POS_DRAWER_KICK_PIN_2,
  ESC_POS_DRAWER_KICK_PIN_5,
  loadQzPrinter,
  disconnectQzPrinter,
  printWithQz,
  resolveDrawerKickHex,
  kickDrawerQz,
} from './print/qz';
export type { DrawerPin, QzPrinterTarget, KickDrawerQzResult } from './print/qz';
export { QzSigningRefusedError } from './print/qz-signing';
export {
  MERGED_POS_INVOICE_PRINT_FORMAT,
  UNSAFE_POS_INVOICE_PRINT_FORMATS,
  resolveSafePosPrintFormat,
  buildLetterheadParams,
} from './print/format';
export { resolveDefaultCustomer, profileLacksDefaultCustomerConfig } from './utils/defaultCustomer';
export type {
  DefaultCustomerEntry,
  DefaultCustomerConfig,
  ResolvedDefaultCustomer,
} from './utils/defaultCustomer';
export { validateFieldValue } from './utils/validateField';
export type { ValidationMessages } from './utils/validateField';
export { validatePhoneNumber, sanitizePhoneNumber, getCountryCallingCode, COUNTRY_CALLING_CODES } from './utils/phoneValidation';
export type { PhoneValidationResult } from './utils/phoneValidation';
export { resolveBrand, clientMessage, type Brand } from './brand';
