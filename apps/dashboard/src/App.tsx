import { Navigate, Route, Routes } from 'react-router'
import { Layout } from './components/Layout'
import { useAuth } from './lib/session'
import { IncidentDetailScreen } from './screens/IncidentDetail'
import { IncidentListScreen } from './screens/IncidentList'
import { SignInScreen } from './screens/SignIn'
import { Skeleton } from './components/ui'

export default function App() {
  const { signedIn, loading } = useAuth()
  if (loading) {
    return (
      <div className="mx-auto max-w-6xl space-y-3 p-8" aria-busy="true" aria-label="Loading">
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-40 w-full" />
      </div>
    )
  }
  if (!signedIn) return <SignInScreen />
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Navigate to="/incidents" replace />} />
        <Route path="incidents" element={<IncidentListScreen />} />
        <Route path="incidents/:id" element={<IncidentDetailScreen tab="overview" />} />
        <Route path="incidents/:id/timeline" element={<IncidentDetailScreen tab="timeline" />} />
        <Route path="*" element={<Navigate to="/incidents" replace />} />
      </Route>
    </Routes>
  )
}
