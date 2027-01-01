import { BrowserRouter, Navigate, Route, Routes } from 'react-router'
import { AuthProvider, useAuth } from './auth/AuthContext'
import AccessRetry from './components/AccessRetry'
import AppShell from './components/AppShell'
import NotInvited from './components/NotInvited'
import SignIn from './components/SignIn'
import AddBookView from './views/AddBookView'
import AnalysisView from './views/AnalysisView'
import ChatView from './views/ChatView'
import HistoryEditView from './views/HistoryEditView'
import HistoryView from './views/HistoryView'
import ImportView from './views/ImportView'
import RateView from './views/RateView'
import SettingsView from './views/SettingsView'
import ToReadView from './views/ToReadView'

function Gate() {
  const { status, user, retryAccess, signOut } = useAuth()
  if (status === 'loading') return <div style={{ display: 'grid', placeItems: 'center', minHeight: '100vh' }}>Loading…</div>
  if (status === 'accessError') return (
    <main className="notinvited-root">
      <div className="notinvited-card">
        <AccessRetry email={user?.email} onRetry={retryAccess} onSignOut={() => void signOut()} />
      </div>
    </main>
  )
  if (status === 'signedOut') return <SignIn />
  if (status === 'notInvited') return <NotInvited />
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<ChatView />} />
          <Route path="history" element={<HistoryView />} />
          <Route path="history/rate" element={<RateView />} />
          <Route path="history/:id/edit" element={<HistoryEditView />} />
          <Route path="to-read" element={<ToReadView />} />
          {/* the Picks tab's old address: bookmarks and installed shortcuts still land */}
          <Route path="recommendations" element={<Navigate to="/to-read" replace />} />
          <Route path="analysis" element={<AnalysisView />} />
          <Route path="add" element={<AddBookView />} />
          <Route path="import" element={<ImportView />} />
          <Route path="settings" element={<SettingsView />} />
          {/* the key section's own address (#192): the chat's "Open Settings" lands on it */}
          <Route path="settings/claude-key" element={<SettingsView section="claude-key" />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}

export default function App() {
  return (
    <AuthProvider>
      <Gate />
    </AuthProvider>
  )
}
