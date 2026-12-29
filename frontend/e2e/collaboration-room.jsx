import React from 'react';
import { createRoot } from 'react-dom/client';
import CollaborationRoom from '../src/CollaborationRoom.jsx';
import '../src/styles.css';

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <CollaborationRoom token="browser-test-token" />
  </React.StrictMode>,
);
