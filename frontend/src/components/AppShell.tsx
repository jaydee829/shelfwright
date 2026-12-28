import { Outlet } from 'react-router'
import './AppShell.css'
import Nav from './Nav'
import RatingsProvider from './RatingsProvider'
import TopBar from './TopBar'

export default function AppShell() {
  return (
    <RatingsProvider>
      <TopBar />
      <Nav />
      <main className="content">
        <Outlet />
      </main>
    </RatingsProvider>
  )
}
