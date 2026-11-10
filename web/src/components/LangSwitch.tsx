import { useLang, type Lang } from '../i18n'

/** 中 / EN 切换。 */
export default function LangSwitch() {
  const [lang, setLang] = useLang()
  const next: Lang = lang === 'zh' ? 'en' : 'zh'
  return (
    <button
      className={lang === 'en' ? 'lang-switch on' : 'lang-switch'}
      title={lang === 'zh' ? 'Switch to English' : '切换到中文'}
      onClick={() => setLang(next)}
    >
      {lang === 'zh' ? 'EN' : '中文'}
    </button>
  )
}