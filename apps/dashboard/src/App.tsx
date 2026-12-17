import { Navigate, Route, Routes } from 'react-router'
import { Layout } from './components/Layout'
import { useAuth } from './lib/session'
import { AuditLogScreen } from './screens/AuditLog'
import { IncidentDetailScreen } from './screens/IncidentDetail'
import { IncidentListScreen } from './screens/IncidentList'
import { OverviewScreen } from './screens/Overview'
import { ServicesScreen } from './screens/Services'
import { SettingsScreen } from './screens/Settings'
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
        <Route index element={<Navigate to="/overview" replace />} />
        <Route path="overview" element={<OverviewScreen />} />
        <Route path="incidents" element={<IncidentListScreen />} />
        <Route path="incidents/:id" element={<IncidentDetailScreen tab="overview" />} />
        <Route path="incidents/:id/trace" element={<IncidentDetailScreen tab="trace" />} />
        <Route path="incidents/:id/timeline" element={<IncidentDetailScreen tab="timeline" />} />
        <Route path="services" element={<ServicesScreen />} />
        <Route path="audit" element={<AuditLogScreen />} />
        <Route path="settings" element={<SettingsScreen />} />
        <Route path="*" element={<Navigate to="/overview" replace />} />
      </Route>
    </Routes>
  )
}
