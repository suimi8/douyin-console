import { Suspense, type CSSProperties, type ReactNode } from 'react'
import { PageActivityProvider } from '../app/PageActivityContext'
import { Loading } from './ui'

/** Hide rather than unmount visited workspaces; only opt-in read polling observes activity. */
export default function KeepAliveTab(props: {
  active: boolean
  children: ReactNode
  style?: CSSProperties
}) {
  return (
    <div hidden={!props.active} style={{ ...props.style, display: props.active ? 'block' : 'none' }}>
      <PageActivityProvider active={props.active}>
        <Suspense fallback={<Loading />}>{props.children}</Suspense>
      </PageActivityProvider>
    </div>
  )
}
