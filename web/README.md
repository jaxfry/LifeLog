# LifeLog Web App

The React web client for LifeLog's evidence-backed memory and Grade 12 School
experience.

## Features

- Universal captures, resumable uploads, files, timeline, summaries, and search
- Life Areas, privacy-aware recall, one review Inbox, and connected sources
- School setup, timetable, Today, Work, Classes, Courses, evidence detail, planning,
  focus sessions, and capability readiness
- Evidence-grounded assistant and operational/device settings
- JWT authentication with automatic refresh

## Technology Stack

- **Framework**: React 19 with Vite
- **Styling**: TailwindCSS for modern, responsive design
- **State Management**: TanStack Query (React Query) for API state
- **Routing**: React Router v7
- **Charts**: Recharts for data visualization
- **Icons**: Lucide React
- **Date Handling**: date-fns
- **HTTP Client**: Axios

## Setup

### Prerequisites

- Node.js 20+ and npm
- LifeLog backend server running (see ../README.md)

### Installation

1. Install dependencies:
   ```bash
   npm ci
   ```

2. Configure environment variables:
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and set:
   - `VITE_API_URL`: URL of your LifeLog backend (default: http://localhost:8000/api/v1)

3. Start the development server:
   ```bash
   npm run dev
   ```

4. Open your browser to http://localhost:5173

### Production Build

Build the application for production:

```bash
npm run build
```

The built files will be in the `dist/` directory. You can serve them with any static file server.

### Preview Production Build

To preview the production build locally:

```bash
npm run preview
```

## Project Structure

```
web/
├── src/
│   ├── components/      # Reusable UI components
│   │   ├── Layout.jsx   # Main layout with sidebar
│   │   └── ProtectedRoute.jsx
│   ├── contexts/        # React contexts
│   │   └── AuthContext.jsx
│   ├── pages/          # Page components
│   │   ├── Login.jsx
│   │   ├── School.jsx
│   │   ├── Captures.jsx
│   │   ├── Inbox.jsx
│   │   ├── Sources.jsx
│   │   └── …
│   ├── services/       # API services
│   │   └── api.js
│   ├── utils/          # Utility functions
│   │   └── dateUtils.js
│   ├── App.jsx         # Main app component
│   ├── main.jsx        # Entry point
│   └── index.css       # Global styles
├── public/             # Static assets
├── .env.example        # Environment variables template
└── package.json
```

## Available Scripts

- `npm run dev` - Start development server
- `npm run build` - Build for production
- `npm run preview` - Preview production build
- `npm run lint` - Run ESLint

## Development

The dashboard currently has lint/build checks but no browser test suite. Add
component and end-to-end coverage alongside new dashboard behavior.

The dashboard uses modern React patterns:

- **React Router** for client-side routing
- **TanStack Query** for server state management with caching
- **Context API** for authentication state
- **Custom hooks** for reusable logic
- **Responsive design** that works on mobile, tablet, and desktop

## API Integration

The dashboard communicates with the LifeLog backend API. All API calls are authenticated using JWT tokens stored in localStorage.

The client consumes the versioned `/api/v1` routes. Keep authoritative business
rules in deterministic server services; the web app presents state and explicit
user decisions.

## Browser Support

- Chrome/Edge (latest)
- Firefox (latest)
- Safari (latest)

## License

[Add your license here]
