import { createContext, useContext } from 'react'
import type { ReactNode } from 'react'

// Outside the page cache, consumers retain their normal active behavior.
const PageActivityContext = createContext(true)

export function PageActivityProvider({ active, children }: { active: boolean; children: ReactNode }) {
  const parentActive = useContext(PageActivityContext)
  return <PageActivityContext.Provider value={parentActive && active}>{children}</PageActivityContext.Provider>
}

// Visibility is advisory: consumers choose which safe background work to pause.
// Changing it never unmounts a page or cancels uploads/provider tasks by itself.
export function usePageActive(): boolean {
  return useContext(PageActivityContext)
}
