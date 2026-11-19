import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AppLayout } from './components/AppLayout';
import { AppProvider } from './context/AppContext';
import { ApprovalsScreen } from './screens/ApprovalsScreen';
import { ArchitectureScreen } from './screens/ArchitectureScreen';
import { AssistantScreen } from './screens/AssistantScreen';
import { MetricsScreen } from './screens/MetricsScreen';
import { TrustConsoleScreen } from './screens/TrustConsoleScreen';

export function App() {
  return (
    <AppProvider>
      <BrowserRouter>
        <Routes>
          <Route element={<AppLayout />}>
            <Route path="/" element={<AssistantScreen />} />
            <Route path="/approvals" element={<ApprovalsScreen />} />
            <Route path="/trust" element={<TrustConsoleScreen />} />
            <Route path="/metrics" element={<MetricsScreen />} />
            <Route path="/architecture" element={<ArchitectureScreen />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </AppProvider>
  );
}
