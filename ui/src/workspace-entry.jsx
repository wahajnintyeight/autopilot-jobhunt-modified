import React from 'react';
import { createRoot } from 'react-dom/client';
import { MantineProvider, createTheme } from '@mantine/core';
import '@mantine/core/styles.css';
import Workspace from './workspace.jsx';

const theme = createTheme({ primaryColor: 'dark', defaultRadius: 'md', fontFamily: '"DM Sans", sans-serif', headings: {fontFamily: '"DM Sans", sans-serif', fontWeight: '700'} });
createRoot(document.getElementById('root')).render(<MantineProvider theme={theme}><Workspace /></MantineProvider>);
