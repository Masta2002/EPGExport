from datetime import datetime
from re import compile as reCompile

from twisted.internet.error import CannotListenError
from twisted.internet.reactor import listenTCP
from twisted.internet.threads import deferToThread
from twisted.web.resource import Resource
from twisted.web.server import NOT_DONE_YET, Site

from Components.config import config
from Components.Network import iNetwork
from Components.Renderer.Picon import getPiconName

from .exporter import epgExporter


class ExportResource(Resource):
	"""Answers a request as soon as the export is done, enigma2 is not blocked in the meantime."""

	isLeaf = True

	def render_GET(self, request):
		state = {"open": True}
		request.notifyFinish().addErrback(lambda x: state.update(open=False))  # The client is gone.

		def send(data, contentType="text/plain; charset=utf-8", code=200):
			if state["open"]:
				request.setResponseCode(code)
				request.setHeader("Content-Type", contentType)
				request.setHeader("Content-Length", str(len(data)))
				request.write(data)
				request.finish()

		self.answer(send)
		return NOT_DONE_YET


class ExportFile(ExportResource):
	CONTENT_TYPES = {"none": "application/xml; charset=utf-8", "gz": "application/gzip", "xz": "application/x-xz"}

	def __init__(self, name, compression):
		ExportResource.__init__(self)
		self.name = name
		self.compression = compression

	def answer(self, send):
		def exported(error, channels=0, events=0):
			if error:
				send(error.encode(), code=500)
			else:
				deferToThread(epgExporter.readFile, self.name, self.compression).addCallbacks(lambda x: send(x, self.CONTENT_TYPES[self.compression]), lambda x: send(x.getErrorMessage().encode(), code=500))

		if epgExporter.isFresh() and not epgExporter.running:
			exported("")
		else:
			epgExporter.run(exported)


class ExportNow(ExportResource):
	def answer(self, send):
		epgExporter.run(lambda error, channels, events: send(error.encode(), code=500) if error else send(f"{channels} channels, {events} events\n".encode()))


class LastUpdate(Resource):
	isLeaf = True

	def render_GET(self, request):  # Always today: the export is made when it is needed.
		request.setHeader("Content-Type", "text/plain; charset=utf-8")
		return f"{datetime.now():%Y-%m-%d}".encode()


class Sources(Resource):
	isLeaf = True

	def render_GET(self, request):  # With the address that the client itself has used.
		request.setHeader("Content-Type", "application/xml; charset=utf-8")
		return epgExporter.getSources(request.getRequestHostname().decode("ascii", "ignore")).encode()


class Picons(Resource):
	isLeaf = True

	def __init__(self):
		Resource.__init__(self)
		self.piconName = reCompile(r"([0-9A-Fa-f]+(?:_[0-9A-Fa-f]+){9})\.png")

	def render_GET(self, request):
		match = self.piconName.fullmatch(b"/".join(request.postpath).decode("ascii", "ignore"))
		path = getPiconName(f"{match.group(1).replace('_', ':')}:") if match else ""
		try:
			with open(path, "rb") as file:
				data = file.read()
		except OSError:
			request.setResponseCode(404)
			return b""
		request.setHeader("Content-Type", "image/svg+xml" if path.endswith(".svg") else "image/png")
		return data


class Overview(Resource):
	isLeaf = True

	def __init__(self, names):
		Resource.__init__(self)
		self.names = names

	def render_GET(self, request):
		request.setHeader("Content-Type", "text/html; charset=utf-8")
		links = "".join(f'<li><a href="/{x}">{x}</a></li>' for x in self.names)
		return f"<!DOCTYPE html><html><head><title>EPG Export</title></head><body><h1>EPG Export</h1><ul>{links}</ul></body></html>".encode()


class WebServer:
	def __init__(self):
		self.listener = None
		self.portNumber = None
		self.error = ""

	def getSite(self):
		root = Resource()
		names = []
		for name in (epgExporter.CHANNELS, epgExporter.PROGRAMS):
			for compression, suffix in epgExporter.SUFFIXES.items():
				names.append(f"{name}{suffix}")
				root.putChild(names[-1].encode(), ExportFile(name, compression))
		for compression in ("gz", "xz"):  # Addresses of version 1.5
			root.putChild(f"epgexport.{compression}".encode(), ExportFile(epgExporter.PROGRAMS, compression))
		for name, resource in ((epgExporter.SOURCES, Sources()), (epgExporter.LAST_UPDATE, LastUpdate()), ("export", ExportNow())):
			names.append(name)
			root.putChild(name.encode(), resource)
		root.putChild(b"picon", Picons())
		root.putChild(b"", Overview(names))
		return Site(root)

	def update(self):
		portNumber = config.plugins.epgexport.port.value if config.plugins.epgexport.webinterface.value else None
		if portNumber != self.portNumber:
			if self.listener:
				self.listener.stopListening()
			self.listener = None
			self.portNumber = None
			self.error = ""
			if portNumber:
				try:
					self.listener = listenTCP(portNumber, self.getSite())
					self.portNumber = portNumber
				except CannotListenError as error:
					self.error = str(error)
					print(f"[EPGExport] Error: {error}")

	def getLocalIP(self):
		addresses = [iNetwork.getAdapterAttribute(x, "ip") for x in iNetwork.getConfiguredAdapters()]
		return next((list(x) for x in addresses if x and len(x) == 4 and any(x)), None)


webServer = WebServer()
