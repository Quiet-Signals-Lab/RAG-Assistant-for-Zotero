// src/App.tsx
import React from "react";
import { HashRouter as Router, Routes, Route } from "react-router-dom";
import AppShell from "./components/layout/AppShell";
import AppBanners from "./components/feedback/AppBanners";
import Settings from "./pages/Settings";
import "./styles/globals.css";
import "./styles/theme.css";
import "./styles/desk.css";
import "./styles/graph.css";
import { ChatProvider } from "./contexts/ChatContext";
import { SessionsProvider } from "./contexts/SessionsContext";
import { ResponseSelectionProvider } from "./contexts/ResponseSelectionContext";
import { SettingsProvider } from "./contexts/SettingsContext";
import { ProfileProvider } from "./contexts/ProfileContext";
import { SearchSettingsProvider } from "./contexts/SearchSettingsContext";
import { DeskProvider } from "./features/desk/DeskContext";
import GraphActions from "./features/graph/GraphActions";

const MainWindow: React.FC = () => (
	<ProfileProvider>
		<SettingsProvider>
			<SearchSettingsProvider>
					<SessionsProvider>
						<ResponseSelectionProvider>
							<DeskProvider>
								<ChatProvider>
									<AppBanners />
									<GraphActions />
									<Routes>
										<Route path="/" element={<AppShell />} />
										<Route path="/settings" element={<Settings />} />
									</Routes>
								</ChatProvider>
							</DeskProvider>
						</ResponseSelectionProvider>
					</SessionsProvider>
			</SearchSettingsProvider>
		</SettingsProvider>
	</ProfileProvider>
);

const App: React.FC = () => (
	<Router>
		<MainWindow />
	</Router>
);

export default App;
