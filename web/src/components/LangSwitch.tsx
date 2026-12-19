import { t, useLang, type Lang } from '../i18n'

/** 中 / EN 切换。 */
export default function LangSwitch() {
  const [lang, setLang] = useLang()
  const next: Lang = lang === 'zh' ? 'en' : 'zh'
  const actionLabel = t('chrome.lang.switchAction')
  return (
    <button
      type="button"
      className={lang === 'en' ? 'lang-switch on' : 'lang-switch'}
      title={actionLabel}
      aria-label={actionLabel}
      onClick={() => setLang(next)}
    >
      {lang === 'zh' ? 'EN' : '中文'}
    </button>
  )
}