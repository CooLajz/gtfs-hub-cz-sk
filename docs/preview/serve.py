from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/gtfs_hub/'):
            self.path='/custom_components/gtfs_hub/www/'+self.path[len('/gtfs_hub/'):]
        return super().do_GET()
ThreadingHTTPServer(('127.0.0.1',18765),Handler).serve_forever()
